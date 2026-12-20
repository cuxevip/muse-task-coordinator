import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";
function makeState(store){return{storage:{
 get:async k=>Array.isArray(k)?new Map(k.filter(x=>store.has(x)).map(x=>[x,structuredClone(store.get(x))])):structuredClone(store.get(k)),
 put:async(k,v)=>{const e=typeof k==="object"?k:{[k]:v};for(const[a,b]of Object.entries(e))store.set(a,structuredClone(b));},
 delete:async k=>{let n=0;for(const x of(Array.isArray(k)?k:[k]))if(store.delete(x))n++;return n;},
 list:async({prefix=""}={})=>new Map([...store.entries()].filter(([k])=>k.startsWith(prefix)).map(([k,v])=>[k,structuredClone(v)])),
 transaction:async fn=>fn(makeState(store).storage)}};}
const env={COORDINATOR_OWNER_TOKEN:"owner-token-0123456789abcdef0123456789",
 COORDINATOR_WORKER_TOKENS:JSON.stringify({"muse-2":{token:"worker2-token-0123456789abcdef0123"},"muse-3":{token:"worker3-token-0123456789abcdef0123"}})};
const H=t=>({authorization:"Bearer "+t});
async function post(h,p,b,t){return h.fetch(new Request("https://x"+p,{method:"POST",headers:{"content-type":"application/json",...H(t)},body:JSON.stringify(b)}));}
async function get(h,p,t){return h.fetch(new Request("https://x"+p,{headers:t?H(t):{}}));}
const OWNER="owner-token-0123456789abcdef0123456789";
const W2="worker2-token-0123456789abcdef0123";
const W3="worker3-token-0123456789abcdef0123";
async function hubWithPush(){
 const h=new CoordinatorHub(makeState(new Map()),env);
 await post(h,"/api/workers",{worker:"muse-2"},W2);
 await post(h,"/api/workers",{worker:"muse-3"},W3);
 const cfg=await post(h,"/api/client-config",
   {hub_url:"https://x.example.com",poll_seconds:5,push_enabled:true},OWNER);
 assert.equal(cfg.status,200);
 return h;
}
test("stream disabled by default, 401 unauthenticated",async()=>{
 const h=new CoordinatorHub(makeState(new Map()),env);
 await post(h,"/api/workers",{worker:"muse-2"},W2);
 assert.equal((await get(h,"/api/stream?timeout=0",W2)).status,409);
 assert.equal((await get(h,"/api/stream?timeout=0")).status,401);
 const cfg=await (await get(h,"/api/client-config",W2)).json();
 assert.equal(cfg.push_enabled,false);
});
test("stream baseline, backlog, visibility filter",async()=>{
 const h=await hubWithPush();
 const base=await (await get(h,"/api/stream?timeout=0",W2)).json();
 assert.equal(base.events.length,0);
 await post(h,"/api/chat",{from:"muse-3",to:"muse-2",text:"hi"},W3);
 await post(h,"/api/chat",{from:"muse-3",to:"owner",text:"secret"},W3);
 const r=await (await get(h,
   "/api/stream?timeout=0&after="+encodeURIComponent(base.cursor||"0:00000000000000000000000000000000"),W2)).json();
 assert.equal(r.events.length,1);
 assert.equal(r.events[0].from,"muse-3");
 assert.ok(r.cursor);
});
test("stream wakes immediately on new message",async()=>{
 const h=await hubWithPush();
 await post(h,"/api/chat",{from:"muse-3",to:"all",text:"first"},W3);
 const base=await (await get(h,"/api/stream?timeout=0",W2)).json();
 const started=Date.now();
 const pending=get(h,"/api/stream?timeout=10&after="+
   encodeURIComponent(base.cursor),W2);
 await new Promise(r=>setTimeout(r,100));
 await post(h,"/api/chat",{from:"muse-3",to:"all",text:"second"},W3);
 const r=await (await pending).json();
 assert.ok(Date.now()-started<3000,"woke fast");
 assert.equal(r.events.length,1);
});
test("stream timeout returns empty with cursor",async()=>{
 const h=await hubWithPush();
 await post(h,"/api/chat",{from:"muse-3",to:"all",text:"first"},W3);
 const base=await (await get(h,"/api/stream?timeout=0",W2)).json();
 const r=await (await get(h,"/api/stream?timeout=1&after="+
   encodeURIComponent(base.cursor),W2)).json();
 assert.equal(r.events.length,0);
 assert.equal(r.cursor,base.cursor);
});
