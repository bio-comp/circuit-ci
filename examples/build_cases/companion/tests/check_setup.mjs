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

// R2: run the real script with real Node Streams and deferred sink/port
// operations. A timeout is not a close; the same page must serialize retries.
function deferred() {
  let resolve;
  const promise=new Promise(r=>{resolve=r;});
  return {promise,resolve};
}
const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function bounded(task) {
  let timer;
  try {
    return await Promise.race([task,new Promise((_,reject)=>{
      timer=setTimeout(()=>reject(Error("setup action did not settle by test deadline")),1500);
    })]);
  } finally { clearTimeout(timer); }
}
async function until(predicate) {
  const deadline=Date.now()+1500;
  while(!predicate()) {
    assert(Date.now()<deadline,"expected cleanup state was not reached");
    await delay(5);
  }
}

function recoveryPage(plans) {
  const fields=Object.fromEntries(["ssid","key","status","join","ethernet","forget"].map(k=>[k,{value:"",disabled:false}]));
  const buttons=[fields.join,fields.ethernet,fields.forget];
  const receipts=[];
  let current=null, requests=0, sequence=0;
  function credentials() {
    fields.ssid.value="forget"; fields.key.value="wired next";
  }
  credentials();
  function createPort(plan) {
    const receipt={write:deferred(),abort:deferred(),close:deferred(),writes:0,aborts:0,closes:0,closed:false,cancelled:false};
    receipts.push(receipt);
    let receiver;
    const port={
      async open(){assert(current===null);current=receipt;},
      readable:new ReadableStream({
        start(ctrl){receiver=ctrl;},
        cancel(){receipt.cancelled=true;}
      }),
      writable:new WritableStream({
        async write(bytes) {
          receipt.writes++;
          const m=new TextDecoder().decode(bytes).match(/^@([0-9a-f]{32}) (.+)\n$/);
          assert(m);
          receipt.id=m[1];
          const expected=m[2].startsWith("wifi ")?"SAVED":m[2]==="forget"?"FORGOTTEN":"WIRED";
          const send=(id)=>{if(!receipt.cancelled) receiver.enqueue(new TextEncoder().encode(id+" "+expected+"\n"));};
          if(plan.rejectWrite) throw Error("fixture secret wired next 7769726564206e657874");
          if(plan.disconnect) {receiver.close();return;}
          if(plan.previousId) send(receipts.at(-2).id);
          if(plan.earlyReply) send(receipt.id);
          if(plan.stallWrite) await receipt.write.promise;
          if(plan.delayWrite) await delay(5);
          if(plan.confirm && !plan.earlyReply) send(receipt.id);
        },
        async abort() {
          receipt.aborts++;
          if(plan.stallAbort) await receipt.abort.promise;
        }
      }),
      async close() {
        assert.equal(port.readable.locked,false);
        assert.equal(port.writable.locked,false);
        assert.equal(current,receipt);
        receipt.closes++;
        if(plan.stallClose) await receipt.close.promise;
        if(plan.rejectClose) throw Error("fixture close error");
        receipt.closed=true; current=null;
      }
    };
    return port;
  }
  const ctx=vm.createContext({
    document:{getElementById:k=>fields[k],querySelectorAll:()=>buttons},
    navigator:{serial:{requestPort:async()=>{
      assert.equal(current,null,"requested another port while ownership unresolved");
      const plan=plans[requests++];
      assert(plan,"unexpected serial request");
      return createPort(plan);
    }}},
    crypto:{getRandomValues(a){a.fill(++sequence);return a;}},
    TextEncoder,TextDecoder,Uint8Array,
    setTimeout:(fn,ms)=>setTimeout(fn,ms===1100?0:ms===5000?35:25),clearTimeout
  });
  vm.runInContext(script,ctx);
  return {fields,buttons,receipts,credentials,requests:()=>requests};
}
function assertPrivate(page) {
  assert.equal(page.fields.key.value,"");
  assert.doesNotMatch(page.fields.status.textContent,/wired next|7769726564206e657874|fixture secret/);
}
function assertUnconfirmed(page) {
  assert.match(page.fields.status.textContent,/Setting not confirmed/);
  assert.doesNotMatch(page.fields.status.textContent,/Settings saved|Saved Wi-Fi removed/);
  assertPrivate(page);
}
async function blocked(page) {
  assert(page.buttons.every(b=>b.disabled));
  assert.match(page.fields.status.textContent,/USB release unconfirmed/);
  assert.match(page.fields.status.textContent,/Unplug the USB cable/);
  assert.match(page.fields.status.textContent,/close this tab/);
  const before=page.requests();
  await page.fields.forget.onclick();
  await page.fields.ethernet.onclick();
  assert.equal(page.requests(),before);
}
async function retryAfterRelease(page) {
  await until(()=>page.buttons.every(b=>!b.disabled));
  assert.equal(page.receipts[0].closed,true);
  assertUnconfirmed(page);
  assert.match(page.fields.status.textContent,/USB released/);
  // An earlier response ID must not confirm this request.
  await bounded(page.fields.forget.onclick());
  assertUnconfirmed(page);
  assert(page.buttons.every(b=>!b.disabled));
  await bounded(page.fields.forget.onclick());
  assert.match(page.fields.status.textContent,/Saved Wi-Fi removed/);
  assertPrivate(page);
  assert.equal(page.requests(),3);
  assert(page.receipts.every(r=>r.closed && r.closes===1 && r.writes===1));
  assert.notEqual(page.receipts[0].id,page.receipts[1].id);
  assert.notEqual(page.receipts[1].id,page.receipts[2].id);
}

// The R2 counterexample deliberately supplies a matching reply before the
// stalled write settles. The expired transaction still cannot claim success.
const stalled=recoveryPage([{stallWrite:true,earlyReply:true},{previousId:true},{previousId:true,confirm:true}]);
let operation=stalled.fields.join.onclick();
try {
  await bounded(operation);
  assertUnconfirmed(stalled); await blocked(stalled);
  assert.equal(stalled.receipts[0].writes,1);
  assert.equal(stalled.receipts[0].aborts,0); // in-flight sink blocks abort
  assert.equal(stalled.receipts[0].closes,0);
} finally {
  stalled.receipts[0].write.resolve();
  await bounded(operation);
}
await retryAfterRelease(stalled);

// Abort itself can remain unsettled even after the write finished.
const aborting=recoveryPage([{stallAbort:true},{previousId:true},{previousId:true,confirm:true}]);
operation=aborting.fields.forget.onclick();
try {
  await bounded(operation);
  assertUnconfirmed(aborting); await blocked(aborting);
  assert.equal(aborting.receipts[0].aborts,1);
  assert.equal(aborting.receipts[0].closes,0);
} finally {aborting.receipts[0].abort.resolve();await bounded(operation);}
await retryAfterRelease(aborting);

// Port.close may hang after both streams are unlocked; never reopen early.
const closing=recoveryPage([{stallClose:true},{previousId:true},{previousId:true,confirm:true}]);
operation=closing.fields.forget.onclick();
try {
  await bounded(operation);
  assertUnconfirmed(closing); await blocked(closing);
  assert.equal(closing.receipts[0].closes,1);
  assert.equal(closing.receipts[0].closed,false);
} finally {closing.receipts[0].close.resolve();await bounded(operation);}
await retryAfterRelease(closing);

// A rejected close is not a successful release. Keep manual recovery
// instructions and deny another serial transaction for this page.
const rejectedClose=recoveryPage([{rejectClose:true}]);
await bounded(rejectedClose.fields.forget.onclick());
assertUnconfirmed(rejectedClose);await blocked(rejectedClose);
assert.equal(rejectedClose.receipts[0].closes,1);

for (const fault of [{rejectWrite:true},{disconnect:true}]) {
  const page=recoveryPage([fault,{previousId:true},{previousId:true,confirm:true}]);
  await bounded(page.fields.join.onclick());
  await retryAfterRelease(page);
}
const delayed=recoveryPage([{delayWrite:true,confirm:true}]);
await bounded(delayed.fields.join.onclick());
assert.match(delayed.fields.status.textContent,/Settings saved/);
assert(delayed.buttons.every(b=>!b.disabled));
assertPrivate(delayed);
const confirmedClosing=recoveryPage([{confirm:true,stallClose:true}]);
operation=confirmedClosing.fields.forget.onclick();
try {
  await bounded(operation);
  assert.match(confirmedClosing.fields.status.textContent,/Saved Wi-Fi removed/);
  await blocked(confirmedClosing);
} finally {confirmedClosing.receipts[0].close.resolve();await bounded(operation);}
await until(()=>confirmedClosing.buttons.every(b=>!b.disabled));
assert.match(confirmedClosing.fields.status.textContent,/Saved Wi-Fi removed/);
assert.doesNotMatch(confirmedClosing.fields.status.textContent,/release unconfirmed/);
console.log("R2 browser: stalled write, delayed write, abort/close stall, rejected close, disconnect, late IDs, verified retry, privacy and exclusive ownership passed");
