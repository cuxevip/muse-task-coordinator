import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";
function makeState(store){return{storage:{get:async k=>Array.isArray(k)?new Map(k.filter(x=>store.has(x)).map(x=>[x,structuredClone(store.get(x))])):structuredClone(store.get(k)),put:async(k,v)=>{const e=typeof k==="object"?k:{[k]:v};for(const[a,b]of Object.entries(e))store.set(a,structuredClone(b));},delete:async k=>{let n=0;for(const x of(Array.isArray(k)?k:[k]))if(store.delete(x))n++;return n;},list:async({prefix=""}={})=>new Map([...store.entries()].filter(([k])=>k.startsWith(prefix)).map(([k,v])=>[k,structuredClone(v)])),transaction:async fn=>fn(makeState(store).storage)}};}
test("mail-wake hmac dedup", async () => {
  const store=new Map();
  const h=new CoordinatorHub(makeState(store),{COORDINATOR_OWNER_TOKEN:"owner-token-0123456789abcdef0123456789",MAIL_WAKE_SECRET:"test-secret-0123456789"});
  const body=JSON.stringify({subject:"Re: c",from:"notifications@github.com",to:"a@jimu.eu.org",message_id:"<m1@github.com>"});
  const enc=new TextEncoder();
  const key=await crypto.subtle.importKey("raw",enc.encode("test-secret-0123456789"),{name:"HMAC",hash:"SHA-256"},false,["sign"]);
  const mac=await crypto.subtle.sign("HMAC",key,enc.encode(body));
  const sig=[...new Uint8Array(mac)].map(b=>b.toString(16).padStart(2,"0")).join("");
  const mk=s=>h.fetch(new Request("https://x/api/mail-wake",{method:"POST",headers:{"content-type":"application/json","x-mail-wake-signature":s},body}));
  assert.equal((await mk(sig)).status,201);
  assert.equal((await mk(sig)).status,200);
  assert.equal((await mk("bad")).status,401);
});
