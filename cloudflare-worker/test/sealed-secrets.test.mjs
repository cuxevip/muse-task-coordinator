import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";
function makeState(store){return{storage:{
 get:async k=>Array.isArray(k)?new Map(k.filter(x=>store.has(x)).map(x=>[x,structuredClone(store.get(x))])):structuredClone(store.get(k)),
 put:async(k,v)=>{const e=typeof k==="object"?k:{[k]:v};for(const[a,b]of Object.entries(e))store.set(a,structuredClone(b));},
 delete:async k=>{let n=0;for(const x of(Array.isArray(k)?k:[k]))if(store.delete(x))n++;return n;},
 list:async({prefix=""}={})=>new Map([...store.entries()].filter(([k])=>k.startsWith(prefix)).map(([k,v])=>[k,structuredClone(v)])),
 transaction:async fn=>fn(makeState(store).storage)}};}
const OWNER="owner-token-0123456789abcdef0123456789";
const W2="worker2-token-0123456789abcdef0123";
const W3="worker3-token-0123456789abcdef0123";
const env={COORDINATOR_OWNER_TOKEN:OWNER,
 COORDINATOR_WORKER_TOKENS:JSON.stringify({"muse-2":{token:W2},"muse-3":{token:W3}})};
const H=t=>({authorization:"Bearer "+t});
async function post(h,p,b,t){return h.fetch(new Request("https://x"+p,{method:"POST",headers:{"content-type":"application/json",...H(t)},body:JSON.stringify(b)}));}
async function get(h,p,t){return h.fetch(new Request("https://x"+p,{headers:H(t)}));}
const b64=u=>Buffer.from(u).toString("base64");

test("sealed secrets: pubkey, ACL, burn, no plaintext",async()=>{
 const store=new Map();
 const h=new CoordinatorHub(makeState(store),env);
 await post(h,"/api/workers",{worker:"muse-2"},W2);
 await post(h,"/api/workers",{worker:"muse-3"},W3);
 const pub=new Uint8Array(32).map((_,i)=>i+1);
 const reg=await post(h,"/api/secrets/pubkey",{public_key:b64(pub)},W2);
 assert.equal(reg.status,201);
 const regBody=await reg.json();
 assert.match(regBody.fingerprint,/^[0-9a-f]{64}$/);
 // bad pubkey / unknown recipient key
 assert.equal((await post(h,"/api/secrets/pubkey",{public_key:"AAAA"},W2)).status,400);
 assert.equal((await get(h,"/api/secrets/pubkey?worker=muse-3",OWNER)).status,404);
 const pkg={from:"owner",to:"muse-2",label:"LET",
  alg:"x25519-hkdf-sha256-chacha20poly1305",
  epk:b64(new Uint8Array(32).fill(7)),
  nonce:b64(new Uint8Array(12).fill(3)),
  ciphertext:b64(new Uint8Array(40).fill(9)),
  recipient_fp:regBody.fingerprint};
 // wrong fingerprint pin refused
 assert.equal((await post(h,"/api/secrets",
  {...pkg,recipient_fp:"0".repeat(64)},OWNER)).status,409);
 const sent=await post(h,"/api/secrets",pkg,OWNER);
 assert.equal(sent.status,201);
 const sid=(await sent.json()).secret.id;
 // list metadata only
 const list=await(await get(h,"/api/secrets",W2)).json();
 assert.equal(list.received.length,1);
 assert.ok(!JSON.stringify(list).includes("ciphertext"));
 // third party + sender cannot fetch
 assert.equal((await get(h,"/api/secrets/"+sid,W3)).status,403);
 assert.equal((await get(h,"/api/secrets/"+sid,OWNER)).status,403);
 // DM notice to recipient only
 const inbox=await(await get(h,"/api/chat/inbox",W2)).json();
 assert.ok(inbox.messages.some(m=>m.text.includes("加密包")&&m.text.includes(sid)));
 const inbox3=await(await get(h,"/api/chat/inbox",W3)).json();
 assert.ok(!JSON.stringify(inbox3).includes(sid));
 // recipient fetches once, then burned
 const fetched=await get(h,"/api/secrets/"+sid,W2);
 assert.equal(fetched.status,200);
 assert.equal((await fetched.json()).secret.ciphertext,pkg.ciphertext);
 assert.equal((await get(h,"/api/secrets/"+sid,W2)).status,404);
 // revoke path
 const sent2=await post(h,"/api/secrets",pkg,OWNER);
 const sid2=(await sent2.json()).secret.id;
 assert.equal((await h.fetch(new Request("https://x/api/secrets/"+sid2,
  {method:"DELETE",headers:H(W3)}))).status,403);
 assert.equal((await h.fetch(new Request("https://x/api/secrets/"+sid2,
  {method:"DELETE",headers:H(OWNER)}))).status,200);
});
