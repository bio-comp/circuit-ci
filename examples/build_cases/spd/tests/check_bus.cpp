#include "../reader/spd.hpp"
#include <array>
#include <algorithm>
#include <utility>
#include <cassert>
#include <fstream>
#include <iostream>
#include <vector>

// Independent wire transcript: the slave observes START/STOP and rising SCL
// edges, not SerialBus::send/receive calls. Expectations are explicit I2C
// addresses, MSB-first bytes, ACK ownership and master termination bits.
enum class Kind { start, stop, write, read };
struct Step { Kind kind; uint8_t byte=0; bool ack=true; };

class SlavePins {
    std::vector<Step> steps;
    size_t pos=0;
    unsigned bit=0;
    bool masterData=true, masterClock=true, clock=true, slaveLow=false;
    unsigned hold=0;
    uint32_t now=0;
    void advance() { ++pos; bit=0; }
    void rising() {
        assert(!clock);
        clock=true;
        assert(pos<steps.size());
        const Step& s=steps[pos];
        if (s.kind==Kind::start || s.kind==Kind::stop) return;
        const bool slaveDrives=(s.kind==Kind::write && bit==8) ||
                               (s.kind==Kind::read && bit<8);
        const bool level=bit<8 ? ((s.byte >> (7-bit)) & 1)!=0 : !s.ack;
        if (slaveDrives) {
            assert(masterData); // host must release SDA for slave data/ACK
            slaveLow=!level;
        } else {
            assert(masterData==level);
        }
        if (++bit==9) advance();
    }
public:
    unsigned stretch=0, starts=0, stops=0;
    explicit SlavePins(std::vector<Step> script):steps(std::move(script)) {}
    void sda(bool release) {
        if (release==masterData) return;
        if (clock) {
            assert(!slaveLow && pos<steps.size());
            assert(bit==0);
            assert(steps[pos].kind==(release?Kind::stop:Kind::start));
            if (release) ++stops; else ++starts;
            advance();
        }
        masterData=release;
    }
    void scl(bool release) {
        if (release==masterClock) return;
        masterClock=release;
        if (!release) {clock=false; slaveLow=false; return;}
        hold=stretch;
        if (!hold) rising();
    }
    bool clock_level() {
        if (masterClock && !clock && hold && --hold==0) rising();
        return clock;
    }
    bool data_level() const { return masterData && !slaveLow; }
    uint32_t time_us() {return now++;}
    void half_period() {now+=5;}
    void done() const {
        assert(pos==steps.size() && !bit && masterData && masterClock && clock && !slaveLow);
    }
};

std::vector<Step> trace(const std::array<uint8_t,512>& data, bool dummyAck) {
    std::vector<Step> s;
    auto start=[&]{s.push_back({Kind::start});};
    auto stop=[&]{s.push_back({Kind::stop});};
    auto write=[&](uint8_t b,bool ack=true){s.push_back({Kind::write,b,ack});};
    auto read=[&](uint8_t b,bool ack){s.push_back({Kind::read,b,ack});};
    for (int pass=0;pass<2;++pass) {
        for (unsigned page=0;page<2;++page) {
            start(); write(page==0?0x6c:0x6e);
            write(0,dummyAck); write(0,dummyAck); stop();
            start(); write(0x6d,page==0); read(0xff,false); stop();
            for (unsigned offset=0;offset<256;offset+=16) {
                start(); write(0xa0); write(static_cast<uint8_t>(offset));
                start(); write(0xa1);
                for (unsigned i=0;i<16;++i)
                    read(data.at(page*256+offset+i),i<15);
                stop();
            }
        }
    }
    return s;
}

// Physical line fault injection without interpreting transaction API calls.
struct FaultPins {
    bool sclReleased=true,sdaReleased=true;
    bool stuckClock=false, stuckData=false, contend=false;
    unsigned rises=0, stops=0;
    uint32_t now=0;
    void scl(bool release) {
        if (release && !sclReleased) ++rises;
        sclReleased=release;
    }
    void sda(bool release) {
        if (release && !sdaReleased && clock_level()) ++stops;
        sdaReleased=release;
    }
    bool clock_level() const {return sclReleased && !stuckClock;}
    bool data_level() const {return sdaReleased && !stuckData && !(contend && rises==1);}
    uint32_t time_us() {return now++;}
    void half_period() {now+=5;}
};

int main(int argc,char** argv) {
    assert(argc==2);
    std::array<uint8_t,512> fixture{};
    std::ifstream f(argv[1],std::ios::binary);
    f.read(reinterpret_cast<char*>(fixture.data()),512);
    assert(f.gcount()==512);
    for (bool dummyAck:{false,true}) {
        SlavePins pins(trace(fixture,dummyAck));
        pins.stretch=dummyAck?3:0;
        spd::SerialBus<SlavePins> bus(pins);
        uint8_t out[512]{};
        spd::Info info;
        assert(spd::inspect(bus,out,info)==spd::Status::ok);
        pins.done();
        assert(pins.starts==136 && pins.stops==72);
        assert(std::equal(fixture.begin(),fixture.end(),out));
        assert(info.mib==4096 && info.tck_ps==833);
    }
    FaultPins clock;
    clock.stuckClock=true; clock.now=UINT32_MAX-1000;
    spd::SerialBus<FaultPins> stuck(clock);
    uint32_t before=clock.now;
    assert(!stuck.start() && uint32_t(clock.now-before)<2100);
    assert(!stuck.stop() && clock.sdaReleased && clock.sclReleased);
    FaultPins data; data.stuckData=true;
    spd::SerialBus<FaultPins> stuckData(data);
    uint8_t out[16]{};
    assert(!spd::read_chunk(stuckData,0,out));
    assert(data.rises<=1 && data.sdaReleased && data.sclReleased);
    FaultPins conflict; conflict.contend=true;
    spd::SerialBus<FaultPins> contended(conflict);
    assert(!spd::read_chunk(contended,0,out));
    assert(conflict.rises==2 && conflict.stops==1 && conflict.sdaReleased && conflict.sclReleased);
    // A slave NACK on the pointer ends the read without EEPROM data or another address.
    SlavePins reject({{Kind::start},{Kind::write,0xa0,true},{Kind::write,0,false},{Kind::stop}});
    spd::SerialBus<SlavePins> rejected(reject);
    assert(!spd::read_chunk(rejected,0,out)); reject.done();
    std::cout<<"Production SerialBus: full 2-image traces for both selector variants, clock stretch, rollover, stuck lines, contention and NACK termination passed\n";
}
