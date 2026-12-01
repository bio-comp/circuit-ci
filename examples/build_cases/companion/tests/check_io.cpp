#include "host_io.hpp"
#include "../firmware/Lantern/lantern_io.h"

// The test supplies only platform I/O. It runs the exact handlers used by
// Lantern.ino; synthetic credentials and addresses never reach a real device.
static const std::string id1="11111111111111111111111111111111";
static const std::string id2="22222222222222222222222222222222";
static const std::string wifi="@"+id1+" wifi 666f72676574 7769726564206e657874\n";
static const std::string erase="@"+id2+" forget\n";
static const std::string report=
    "+CIPETH:ip:192.0.2.42\r\n+CIPETH:gateway:192.0.2.1\r\n"
    "+CIPETH:netmask:255.255.255.0\r\nOK\r\n";

static void reset() {
    prefs={}; WiFi={}; WiFi.STA.owner=&WiFi; Serial=HardwareSerial{}; modem=HardwareSerial{1};
    fakeTime=0; resetUsb(); usbDiscard=false; setupClock=0; settingsFault=false;
    useWifi=false; querying=false; haveReply=false; badReply=false; prefsReady=false;
    probeEnabled=false; pingQuery=false; pending={}; last={}; echoResult={};
    modemSync=Sync::awaitReady; uartLen=0; uartCR=false; uartOverflow=false;
    lastQuery=0; lastReply=0; lastPingStart=0; lastPingDone=0;
    linkChanged=false; commandEcho=false; pingTimeout=false; pendingPing=-1;
    loadSettings();
}
static void usb(const std::string& s) {
    Serial.input(s);
    do { serviceUsb(); } while(Serial.available());
}
static void uart(uint32_t now,const std::string& s="") {
    modem.input(s);
    do { serviceModem(now); } while(!useWifi && modem.available());
}
static void start() {
    uart(100,"ready\r\n");
    assert(modemSync==Sync::synchronized);
    uart(2400);
    assert(querying && modem.tx=="AT+CIPETH?\r\n");
}
static void saved() {
    usb(wifi);
    assert(Serial.tx==id1+" SAVED\n");
    assert(useWifi && prefs.isKey("wifi_cfg") && !WiFi.persisted);
    assert(WiFi.ssid=="forget" && WiFi.key=="wired next");
}
static void erased() {
    assert(Serial.tx==id2+" FORGOTTEN\n" && prefs.values.empty());
    assert(WiFi.eraseCalled && WiFi.currentMode==WIFI_OFF && !useWifi && !probeEnabled);
    assert(WiFi.ssid.empty() && WiFi.key.empty());
}
static void quarantined() {
    assert(modemSync==Sync::quarantined && !querying && !haveReply && badReply);
}
int main() {
    reset(); saved();
    Serial.tx.clear(); usb(erase); erased();
    // Every strict prefix of the credential frame, including an interrupted
    // final byte before newline, is inert; a new cancel/erase frame supersedes it.
    for(size_t cut=0;cut<wifi.size();++cut) {
        reset(); saved(); Serial.tx.clear();
        usb(wifi.substr(0,cut));
        assert(Serial.tx.empty() && useWifi);
        usb("@"+id2+" cancel\n");
        assert(Serial.tx==id2+" CANCELLED\n" && useWifi && prefs.isKey("wifi_cfg"));
        Serial.tx.clear(); usb(wifi.substr(0,cut)); usb(erase); erased();
    }
    reset(); saved(); Serial.tx.clear(); usb("wifi\nforget\n");
    assert(Serial.tx=="FORGOTTEN\n" && prefs.values.empty());
    reset(); fakeTime=UINT32_MAX-100; usb(wifi.substr(0,wifi.size()-1));
    fakeTime+=60000; usb("\n"); assert(Serial.tx.empty() && !prefs.isKey("wifi_cfg"));
    saved(); Serial.tx.clear(); usb(erase); erased();
    reset(); usb("@"+id1+" wifi 00 7769726564206e657874\n");
    assert(Serial.tx==id1+" ERR\n" && prefs.values.empty());
    reset(); usb("@"+id1+" wifi "+std::string(64,'a')+" "+std::string(126,'b')+"\n");
    assert(Serial.tx==id1+" SAVED\n" && strlen(config.ssid)==32 && strlen(config.key)==63);
    reset(); usb("@"+id1+" "+std::string(300,'a')+"\n");
    assert(Serial.tx.empty() && !prefs.isKey("wifi_cfg")); saved();
    reset(); prefs.writeFail=true; usb(wifi);
    assert(Serial.tx==id1+" ERR\n" && !useWifi && settingsFault && prefs.values.empty());
    prefs.writeFail=false; Serial.tx.clear(); saved();
    reset(); prefs.readFail=true; usb(wifi);
    assert(Serial.tx==id1+" ERR\n" && !useWifi && settingsFault);
    prefs.readFail=false; Serial.tx.clear(); saved();
    reset(); saved(); prefs.clearFail=true; Serial.tx.clear(); usb(erase);
    assert(Serial.tx==id2+" ERR\n" && !useWifi && prefs.isKey("wifi_cfg"));
    prefs.clearFail=false; Serial.tx.clear(); usb(erase); erased();
    reset(); saved(); WiFi.eraseFail=true; Serial.tx.clear(); usb(erase);
    assert(Serial.tx==id2+" ERR\n" && !useWifi && settingsFault && prefs.values.empty());
    WiFi.eraseFail=false; Serial.tx.clear(); usb(erase); erased();
    reset(); saved(); WiFi.modeFail=true; Serial.tx.clear(); usb(erase);
    assert(Serial.tx==id2+" ERR\n" && settingsFault);
    WiFi.modeFail=false; Serial.tx.clear(); usb(erase); erased();
    reset(); prefs.beginFail=true; loadSettings(); usb(wifi);
    assert(Serial.tx==id1+" ERR\n" && !useWifi && settingsFault);
    reset(); saved(); useWifi=false; config={}; loadSettings();
    assert(useWifi && WiFi.ssid=="forget" && WiFi.key=="wired next");
    Serial.tx.clear(); usb("@"+id2+" wired\n");
    assert(Serial.tx==id2+" WIRED\n" && !useWifi && prefs.isKey("wifi_cfg"));
    reset(); prefs.putString("ssid","legacy"); prefs.putString("key","legacy-key");
    loadSettings(); assert(!useWifi); usb(erase); erased();
    reset(); assert(toggleProbe() && probeEnabled && prefs.getBool("probe",false));
    prefs.writeFail=true; assert(!toggleProbe() && !probeEnabled && settingsFault);
    reset(); prefs.readFail=true; assert(!toggleProbe() && !probeEnabled && settingsFault);

    // The actual R1 timeline. Never issue request B after A's timeout.
    reset(); start(); uart(3900); quarantined(); uart(4800); uart(4810,report);
    assert(modem.tx=="AT+CIPETH?\r\n" && lastReply==0); quarantined();
    uart(9000,"ready\r\n"+report); quarantined();
    // New coordinated boot, complete response and next valid response.
    reset(); uart(2400); assert(modem.tx.empty()); start();
    uart(2410,"AT+CIPETH?\r\n"+report);
    assert(haveReply && !badReply && lastReply==2410 && !querying);
    uart(4800); uart(4810,report);
    assert(haveReply && !badReply && lastReply==4810);
    uart(4820,"+ETH_DISCONNECTED\r\n"); assert(!haveReply && badReply);
    uart(7200); uart(7210,report); assert(haveReply && lastReply==7210);
    reset(); start(); uart(2410,"+CIPETH:ip:192.0.2.42\r\n"); uart(3900); quarantined();
    uart(4800,report); quarantined();
    for(const auto& invalid:std::vector<std::string>{"OK\r\n","ERROR\r\n","+PING:12\r\nOK\r\n",
            "+CIPETH:ip:999.2.3.4\r\n",std::string(120,'X')+"\r\n",
            "+CIPETH:ip:192.0.2.42\rX\n","AT+PING=bad\r\n","busy p...\r\n"}) {
        reset(); start(); uart(2410,invalid); quarantined(); uart(4810,report); quarantined();
    }
    reset(); start(); uart(2410,"+ETH_GOT_IP\r\n"+report);
    assert(!haveReply && !querying && modemSync==Sync::synchronized);
    uart(4800); uart(4810,report); assert(haveReply);
    uart(7000,report); quarantined(); // unexpected complete idle response
    reset(); uart(UINT32_MAX-3000,"ready\r\n"); assert(querying);
    uart(UINT32_MAX-2990,report); assert(haveReply);
    uart(UINT32_MAX-600); assert(querying); uart(899); quarantined();
    // Ping starts only after a recent addressed report and explicit preference.
    reset(); start(); uart(2410,report); uart(15000); uart(15010,report);
    probeEnabled=true; uart(17400);
    assert(pingQuery && querying);
    uart(17410,"+PING:12\r\nOK\r\n");
    assert(echoResult.valid && echoResult.ms==12 && !querying);
    reset(); start(); uart(2410,report); uart(15000); uart(15010,report);
    probeEnabled=true; uart(17400); uart(17410,report); quarantined();
    reset(); start(); uart(2410,report); uart(15000); uart(15010,report);
    probeEnabled=true; uart(17400); uart(21400); quarantined();
    reset(); start(); saved(); assert(useWifi && modemSync==Sync::quarantined);
    uart(4800,report); assert(useWifi && !haveReply);
    puts("Firmware: interrupted frames, recovery, storage/erase failures, modem synchronization, rollover and Wi-Fi controls passed");
}
