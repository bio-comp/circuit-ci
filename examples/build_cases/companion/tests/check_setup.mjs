import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
const html=fs.readFileSync(new URL("../firmware/setup.html",import.meta.url),"utf8");
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
const stale="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
let next=0;
async function session(mode, behavior="good") {
  const fields=Object.fromEntries(["ssid","key","status","join","ethernet","forget"].map(k=>[k,{value:""}]));
  fields.ssid.value="forget"; fields.key.value="wired next";
  let receiver;
  const lines=[];
  const port={
    async open(){}, async close(){},
    readable:new ReadableStream({start(ctrl){receiver=ctrl;}}),
    writable:new WritableStream({write(bytes){
      const command=new TextDecoder().decode(bytes);
      lines.push(command);
      const m=command.match(/^@([0-9a-f]{32}) (.+)\n$/);
      assert(m);
      const [,id,body]=m;
      const expected=body.startsWith("wifi ")?"SAVED":body==="forget"?"FORGOTTEN":"WIRED";
      const send=s=>receiver.enqueue(new TextEncoder().encode(s));
      send(stale+" "+expected+"\r\n");
      if(behavior==="disconnect"){receiver.close();return;}
      if(behavior==="stale-only")return;
      if(behavior==="overflow"){send("x".repeat(4100));return;}
      if(behavior==="write-fail")throw Error("do not echo private contents");
      if(behavior==="error"){send(id+" ERR\n");return;}
      if(behavior==="wrong"){send(id+" WIRED\n");return;}
      send(id.slice(0,13));send(id.slice(13)+" "+expected+"\r\n");
    }})
  };
  const ctx=vm.createContext({
    document:{getElementById:k=>fields[k],querySelectorAll:()=>[]},
    navigator:{serial:{requestPort:async()=>port}},
    crypto:{getRandomValues(a){a.fill(++next);return a;}},
    TextEncoder,TextDecoder,Uint8Array,
    setTimeout:(fn,ms)=>setTimeout(fn,ms===1100?0:25),clearTimeout
  });
  vm.runInContext(script,ctx);await fields[mode].onclick();
  assert.equal(fields.key.value,"");
  assert(!fields.status.textContent.includes("wired next"));
  return {lines,status:fields.status.textContent};
}
const joined=await session("join");
assert.deepEqual(joined.lines,["@01010101010101010101010101010101 wifi 666f72676574 7769726564206e657874\n"]);
assert.match(joined.status,/Settings saved/);
assert.match((await session("forget")).status,/removed from active/);
assert.match((await session("ethernet")).status,/Ethernet selected/);
for(const mode of ["join","forget","ethernet"]) {
  for(const fault of ["disconnect","stale-only","overflow","write-fail","error"]) {
    assert.match((await session(mode,fault)).status,/not confirmed/);
  }
}
assert.match((await session("forget","wrong")).status,/not confirmed/);
const retry=await session("join");
assert.match(retry.status,/Settings saved/);
assert.notEqual(retry.lines[0].slice(1,33),joined.lines[0].slice(1,33));
console.log("Browser: atomic framing, command-like credentials, unique IDs, retry, stale reply, disconnect, overflow, wrong result and write error controls passed");
