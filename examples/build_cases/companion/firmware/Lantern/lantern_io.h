#pragma once
#include "ethernet_report.h"

// Production USB and UART handlers, shared with the synthetic host harness.
// Platform Serial, Preferences and WiFi interfaces are provided by the sketch.
HardwareSerial modem(1);
Preferences prefs;
ModemReport pending, last;
constexpr int kRx = 14, kTx = 21;
constexpr uint16_t night=0x0884, mist=0xB617, turquoise=0x2E94, warm=0xFCE9, ink=0xFFFF;
uint32_t lastQuery=0, lastReply=0, lastDraw=0, sampleClock=0;
bool querying=false, haveReply=false, badReply=false, useWifi=false, touchPresent=false;
bool touchDown=false, keyDown=false;
int page=0;
char uartLine[88], usbLine[240];
size_t uartLen=0, usbLen=0;
bool uartOverflow=false, uartCR=false, usbOverflow=false, usbFramed=false;
bool usbDiscard=false;
uint32_t setupClock=0;
// Runtime authorization is never reconstructed from durable preferences.
bool probeEnabled=false, probePreferenceFault=false;
bool pingQuery=false, prefsReady=false, settingsFault=false;
EchoResult echoResult;
uint32_t lastPingStart=0, lastPingDone=0, keyClock=0;
int pendingPing=-1;
bool pingTimeout=false, linkChanged=false, commandEcho=false;
enum class Sync { awaitReady, synchronized, quarantined };
Sync modemSync=Sync::awaitReady;

uint32_t historyClock=0;
uint8_t history[24]{};
size_t historyPos=0, historySize=0;

// One versioned blob avoids publishing a mismatched SSID/key pair. Older
// separate credentials are not auto-loaded; explicit forget clears all keys.
struct WifiConfig {
  uint8_t version=1, enabled=0;
  char ssid[33]{}, key[64]{};
};
WifiConfig config;

bool validConfig(const WifiConfig& c) {
  if(c.version!=1 || c.enabled>1 || !memchr(c.ssid,0,sizeof c.ssid) ||
     !memchr(c.key,0,sizeof c.key)) return false;
  const size_t n=strlen(c.ssid), k=strlen(c.key);
  return (n>0 && k>=8) || (!c.enabled && n==0 && k==0);
}

void quarantineModem() {
  modemSync=Sync::quarantined; querying=false; haveReply=false; badReply=true;
  last={}; pending={}; echoResult.valid=false; uartLen=0; uartOverflow=false; uartCR=false;
}

void revokeProbe() {
  probeEnabled=false;
  echoResult.valid=false;
  // A probe already sent cannot be recalled. Do not promote its result
  // after revocation, even if the user reauthorizes before it completes.
  if (querying && pingQuery) linkChanged=true;
}

bool selectWifi(bool enabled) {
  revokeProbe();
  // Switching transports cannot establish a UART synchronization boundary.
  if (enabled || useWifi || querying) quarantineModem();
  useWifi=false; historyPos=0; historySize=0;
  haveReply=false; last={}; echoResult.valid=false;
  WiFi.setAutoReconnect(false);
  if (!WiFi.mode(WIFI_OFF)) return false;
  if (!enabled) return true;
  WiFi.persistent(false);
  if (!WiFi.STA.begin(false)) return false;
  WiFi.setAutoReconnect(true);
  WiFi.begin(config.ssid,config.key); // asynchronous association; not an approval
  useWifi=true;
  return true;
}

void settingsFailed() {
  settingsFault=true;
  revokeProbe();
  selectWifi(false);
}

bool saveConfig(const WifiConfig& candidate) {
  WifiConfig readback;
  if (!prefsReady || !validConfig(candidate) ||
      prefs.putBytes("wifi_cfg",&candidate,sizeof candidate)!=sizeof candidate ||
      prefs.getBytes("wifi_cfg",&readback,sizeof readback)!=sizeof readback ||
      memcmp(&candidate,&readback,sizeof candidate)!=0) {
    settingsFailed(); return false;
  }
  config=candidate;
  if (!selectWifi(config.enabled!=0)) {settingsFailed(); return false;}
  settingsFault=false;
  return true;
}

bool forgetConfig() {
  // Clear both our Preferences namespace (including legacy fields) and the
  // SDK's AP config. Initialize in flash-persistent mode specifically for
  // erasure; normal provisioning never writes credentials to SDK NVS.
  const bool stopped=selectWifi(false);
  config={};
  const bool cleared=prefsReady && prefs.clear();
  probePreferenceFault=!cleared;
  bool erased=false;
  if (stopped) {
    WiFi.persistent(true);
    if (WiFi.STA.begin(false)) {
      WiFi.setAutoReconnect(false);
      erased=WiFi.eraseAP();
    }
  }
  const bool off=WiFi.mode(WIFI_OFF);
  WiFi.persistent(false);
  settingsFault=!(stopped && cleared && erased && off);
  return !settingsFault;
}

void loadSettings() {
  prefsReady=prefs.begin("lantern",false);
  config={}; revokeProbe(); probePreferenceFault=false;
  if (!prefsReady) {settingsFailed(); return;}
  if (prefs.isKey("wifi_cfg")) {
    if (prefs.getBytes("wifi_cfg",&config,sizeof config)!=sizeof config || !validConfig(config)) {
      config={}; settingsFailed(); return;
    }
  }
  // The old "probe" key is a recorded preference, not boot authorization.
  if (!selectWifi(config.enabled!=0)) settingsFailed();
}

bool toggleProbe() {
  const bool desired=!probeEnabled;
  revokeProbe(); // revocation is immediate, independent of NVS success.
  if (useWifi || settingsFault || !prefsReady ||
      prefs.putBool("probe",desired)!=1 ||
      prefs.getUChar("probe",0xff)!=static_cast<uint8_t>(desired)) {
    probePreferenceFault=true;
    return false;
  }
  probePreferenceFault=false;
  probeEnabled=desired; // explicit current-session authorization only.
  return true;
}

const char* probeOffLabel() {
  if (probePreferenceFault) return "Probe off; pref unconfirmed";
  if (settingsFault) return "Probe off; settings uncertain";
  return "Gateway probe off (session)";
}

int hexDigit(char c) {
  if(c>='0' && c<='9') return c-'0';
  if(c>='a' && c<='f') return c-'a'+10;
  return -1;
}

bool decodeHex(const char* in,char* out,size_t max,size_t min) {
  const size_t len=strlen(in);
  if(len%2 || len/2<min || len/2>max) return false;
  for(size_t i=0;i<len/2;++i) {
    int hi=hexDigit(in[2*i]),lo=hexDigit(in[2*i+1]);
    if(hi<0 || lo<0 || (hi==0 && lo==0)) return false;
    out[i]=static_cast<char>(hi*16+lo);
  }
  out[len/2]=0;
  return true;
}

// Every mutating request is a single @<32 hex id> command line. A new @
// discards an incomplete frame even if no newline ever arrived. Credentials
// are hex-encoded, not bare command tokens. A reply echoes only the ID/status.
void reply(const char* id,const char* status) {Serial.printf("%s %s\n",id,status);}
void command(char* s) {
  if(!strcmp(s,"next")) {page=(page+1)%3; return;}
  if(!strcmp(s,"forget")) {Serial.println(forgetConfig()?"FORGOTTEN":"ERR storage or Wi-Fi"); return;}
  if(strlen(s)<34 || s[32]!=' ') return;
  for(size_t i=0;i<32;++i) if(hexDigit(s[i])<0) return;
  s[32]=0;
  char* op=s+33;
  if(!strcmp(op,"cancel")) {reply(s,"CANCELLED"); return;}
  if(!strcmp(op,"forget")) {reply(s,forgetConfig()?"FORGOTTEN":"ERR"); return;}
  if(!strcmp(op,"wired")) {
    WifiConfig c=config; c.enabled=0;
    reply(s,saveConfig(c)?"WIRED":"ERR"); return;
  }
  if(strncmp(op,"wifi ",5)!=0) {reply(s,"ERR");return;}
  char* network=op+5;
  char* separator=strchr(network,' ');
  if(!separator) {reply(s,"ERR"); return;}
  *separator=0;
  WifiConfig c; c.enabled=1;
  if(!decodeHex(network,c.ssid,32,1) || !decodeHex(separator+1,c.key,63,8)) {
    reply(s,"ERR"); return;
  }
  reply(s,saveConfig(c)?"SAVED":"ERR");
  c={};
}

void resetUsb() {
  memset(usbLine,0,sizeof usbLine);
  usbLen=0; usbOverflow=false; usbFramed=false;
}
void serviceUsb() {
  if ((usbFramed || usbLen) && elapsed(millis(),setupClock,60000)) {
    resetUsb(); usbDiscard=true;
  }
  for(int count=0;count<256 && Serial.available();++count) {
    const char c=static_cast<char>(Serial.read());
    if(c=='@') {
      resetUsb(); usbFramed=true; usbDiscard=false; setupClock=millis();
    } else if(c=='\n') {
      usbLine[usbLen]=0;
      if(!usbDiscard && !usbOverflow && (usbFramed || !strcmp(usbLine,"next") ||
         !strcmp(usbLine,"forget"))) command(usbLine);
      resetUsb(); usbDiscard=false;
    } else if(!usbDiscard) {
      if(!usbLen && !usbFramed) setupClock=millis();
      if(c==0 || c=='\r' || usbLen>=sizeof usbLine-1) usbOverflow=true;
      else usbLine[usbLen++]=c;
    }
  }
}

bool linkNotice(const char* s) {
  return !strcmp(s,"+ETH_CONNECTED") || !strcmp(s,"+ETH_GOT_IP") ||
         !strcmp(s,"+ETH_DISCONNECTED");
}

void modemLine(uint32_t now,const char* line) {
  if(!*line) return;
  if(modemSync==Sync::quarantined) return;
  if(modemSync==Sync::awaitReady) {
    if(!strcmp(line,"ready")) modemSync=Sync::synchronized;
    return;
  }
  if(linkNotice(line)) {
    haveReply=false; badReply=true; echoResult.valid=false;
    if(querying) linkChanged=true;
    return;
  }
  if(!querying) {quarantineModem(); return;}
  char expected[48];
  if(pingQuery) snprintf(expected,sizeof expected,"AT+PING=\"%s\"",echoResult.gateway);
  else snprintf(expected,sizeof expected,"AT+CIPETH?");
  if(!strcmp(line,expected) && !commandEcho && pending.seen==0) {
    commandEcho=true; return;
  }
  if(pingQuery) {
    if(!strncmp(line,"+PING:",6)) {
      if(pending.seen) {quarantineModem();return;}
      pending.seen=1; pingTimeout=!strcmp(line,"+PING:TIMEOUT");
      pendingPing=pingMilliseconds(line);
      if(pendingPing<0 && !pingTimeout) quarantineModem();
    } else if(!strcmp(line,"OK") || !strcmp(line,"ERROR")) {
      const bool ok=!strcmp(line,"OK") && pending.seen==1 && pendingPing>=0;
      const bool timeout=!strcmp(line,"ERROR") && pending.seen==1 && pingTimeout;
      if(!ok && !timeout) {quarantineModem();return;}
      querying=false; lastPingDone=now;
      if(!linkChanged && probeEnabled && !probePreferenceFault && !settingsFault)
        echoResult.finish(ok?pendingPing:-1);
    } else {quarantineModem();}
    return;
  }
  if(!strcmp(line,"OK")) {
    if(!pending.complete()) {quarantineModem();return;}
    querying=false;
    if(!linkChanged) {last=pending; lastReply=now; haveReply=true; badReply=false;}
  } else if(!strncmp(line,"+CIPETH:",8)) {
    pending.line(line);
    if(pending.invalid) quarantineModem();
  } else {quarantineModem();}
}

void serviceModem(uint32_t now) {
  if(useWifi) return;
  // Without a response identifier, a timeout leaves an unresolved outstanding
  // request. Never send B or promote a late A. Only a new coordinated cold boot
  // (host and modem) and a fresh ready indication can start a new epoch.
  if(querying && elapsed(now,lastQuery,pingQuery?4000:1500)) quarantineModem();
  for(int count=0;count<256 && modem.available();++count) {
    char c=static_cast<char>(modem.read());
    if(modemSync==Sync::quarantined) continue;
    if(c=='\n') {
      uartLine[uartLen]=0;
      if(uartOverflow) quarantineModem();
      else modemLine(now,uartLine);
      uartLen=0; uartOverflow=false; uartCR=false;
    } else if(c=='\r') {
      if(uartCR) uartOverflow=true;
      uartCR=true;
    } else if(c==0 || uartCR || uartLen>=sizeof uartLine-1) {
      uartOverflow=true;
    } else uartLine[uartLen++]=c;
  }
  // Read existing bytes first: never silently drop an idle late response.
  if(modem.available() || uartLen || uartCR || uartOverflow ||
     modemSync!=Sync::synchronized || querying || !elapsed(now,lastQuery,2400)) return;
  pending={}; linkChanged=false; commandEcho=false;
  pingQuery=!settingsFault && !probePreferenceFault && probeEnabled && haveReply && !badReply && !elapsed(now,lastReply,4000) &&
            last.addressed() && strcmp(last.gateway,"0.0.0.0") && elapsed(now,lastPingStart,15000);
  if(pingQuery) {
    echoResult.begin(last.gateway); pendingPing=-1; pingTimeout=false;
    modem.printf("AT+PING=\"%s\"\r\n",echoResult.gateway); lastPingStart=now;
  } else modem.print("AT+CIPETH?\r\n");
  querying=true; lastQuery=now;
}
