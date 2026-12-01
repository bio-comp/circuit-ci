#pragma once
#include <cassert>
#include <cstdarg>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <deque>
#include <map>
#include <string>
#include <vector>

using String=std::string;
inline uint32_t fakeTime=0;
inline uint32_t millis(){return fakeTime;}
struct HardwareSerial {
    std::deque<char> rx;
    std::string tx;
    explicit HardwareSerial(int=0){}
    int available() const {return static_cast<int>(rx.size());}
    int read(){char c=rx.front();rx.pop_front();return static_cast<unsigned char>(c);}
    void input(const std::string& s){for(char c:s)rx.push_back(c);}
    void print(const char* s){tx+=s;}
    void println(const char* s){tx+=s;tx+="\n";}
    void printf(const char* fmt,...){
        char b[256];va_list args;va_start(args,fmt);
        int n=vsnprintf(b,sizeof b,fmt,args);va_end(args);
        assert(n>=0 && n<static_cast<int>(sizeof b));tx+=b;
    }
};
inline HardwareSerial Serial;
struct Preferences {
    std::map<std::string,std::vector<uint8_t>> values;
    bool writeFail=false, clearFail=false, readFail=false, beginFail=false;
    bool begin(const char*,bool){return !beginFail;}
    bool clear(){if(clearFail)return false;values.clear();return true;}
    bool isKey(const char* k){return values.count(k)!=0;}
    size_t putBytes(const char* k,const void* p,size_t n){
        if(writeFail)return 0;
        auto b=static_cast<const uint8_t*>(p);values[k]={b,b+n};return n;
    }
    size_t getBytesLength(const char* k){return isKey(k)?values.at(k).size():0;}
    size_t getBytes(const char* k,void* p,size_t n){
        size_t len=getBytesLength(k);
        if(readFail||!len||len>n)return 0;
        memcpy(p,values.at(k).data(),len);return len;
    }
    size_t putBool(const char* k,bool v){uint8_t b=v;return putBytes(k,&b,1);}
    uint8_t getUChar(const char* k,uint8_t fallback){uint8_t b=0;return getBytes(k,&b,1)==1?b:fallback;}
    bool getBool(const char* k,bool fallback){return getUChar(k,fallback?1:0)==1;}
    size_t putString(const char* k,const char* s){return putBytes(k,s,strlen(s));}
    String getString(const char* k,const char* fallback){
        if(!isKey(k))return fallback;
        auto& b=values.at(k);return {b.begin(),b.end()};
    }
};
constexpr int WIFI_OFF=0,WIFI_STA=1;
struct FakeWifi {
    bool modeFail=false, eraseFail=false, eraseCalled=false, connected=false;
    bool persisted=true;
    int currentMode=WIFI_OFF;
    std::string ssid,key;
    bool disconnect(bool off,bool erase){connected=false;if(off)currentMode=WIFI_OFF;if(erase){ssid.clear();key.clear();}return !eraseFail;}
    void persistent(bool b){persisted=b;}
    bool mode(int m){if(modeFail)return false;currentMode=m;if(m==WIFI_OFF)connected=false;return true;}
    bool setAutoReconnect(bool){return true;}
    struct Station { FakeWifi* owner; bool begin(bool connect){assert(!connect);return owner->mode(WIFI_STA);} };
    Station STA{this};
    bool eraseAP(){eraseCalled=true;if(eraseFail)return false;ssid.clear();key.clear();return true;}
    int begin(const char* s,const char* k){ssid=s;key=k;connected=true;return 0;}
};
inline FakeWifi WiFi;
