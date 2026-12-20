import hashlib,hmac,json,os,sys,threading,unittest,urllib.request,urllib.error
from http.server import ThreadingHTTPServer
sys.path.insert(0,".")
from coordinator import TaskQueue
from coordinator.web import make_handler
class T(unittest.TestCase):
 def setUp(self):
  os.environ["MAIL_WAKE_SECRET"]="test-secret-0123456789"
  self.q=TaskQueue(); self.srv=ThreadingHTTPServer(("127.0.0.1",0),make_handler(self.q,token="owner-token-0123456789abcdef0123456789"))
  threading.Thread(target=self.srv.serve_forever,daemon=True).start()
  self.base=f"http://127.0.0.1:{self.srv.server_address[1]}"
 def tearDown(self): self.srv.shutdown(); self.srv.server_close()
 def post(self,body,sig=None):
  raw=json.dumps(body).encode()
  s=sig or hmac.new(b"test-secret-0123456789",raw,hashlib.sha256).hexdigest()
  req=urllib.request.Request(self.base+"/api/mail-wake",data=raw,headers={"Content-Type":"application/json","X-Mail-Wake-Signature":s})
  try:
   with urllib.request.urlopen(req) as r: return r.status,json.loads(r.read())
  except urllib.error.HTTPError as e: return e.code,json.loads(e.read())
 def test_ok_dedup_bad_sig(self):
  b={"subject":"Re: comment","from":"notifications@github.com","to":"a@jimu.eu.org","message_id":"<m1@github.com>"}
  st,r=self.post(b); self.assertEqual(st,201,r)
  st2,r2=self.post(b); self.assertEqual(st2,200); self.assertTrue(r2["deduplicated"])
  self.assertEqual(self.post(b,sig="bad")[0],401)
  t=list(self.q._tasks.values())[0]
  self.assertEqual(t.assigned_worker,"muse-main"); self.assertEqual(t.context,"mail_wake")
if __name__=="__main__": unittest.main()
