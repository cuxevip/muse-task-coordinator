import sys, threading, time, unittest
sys.path.insert(0, ".")
from coordinator import TaskQueue, Dispatcher, summarize, TaskStatus

class TestCoordinator(unittest.TestCase):
    def test_parallel_and_dependency(self):
        order=[]; lock=threading.Lock()
        def worker(t):
            time.sleep(0.05)
            with lock: order.append(t.title)
            return "ok-"+t.title
        q=TaskQueue(); a=q.add("A","p"); b=q.add("B","p")
        q.add("C","p",depends_on=[a.id,b.id])
        counts=Dispatcher(q,worker,max_parallel=2).run_all()
        self.assertEqual(counts["done"],3)
        self.assertEqual(order[-1],"C")  # dependency runs last
    def test_retry_then_fail(self):
        def bad(t): raise RuntimeError("boom")
        q=TaskQueue(); q.add("X","p")
        counts=Dispatcher(q,bad).run_all()
        self.assertEqual(counts["failed"],1)
    def test_dependency_failed(self):
        def worker(t):
            if t.title=="A": raise RuntimeError("x")
            return "ok"
        q=TaskQueue(); a=q.add("A","p"); q.add("B","p",depends_on=[a.id])
        counts=Dispatcher(q,worker).run_all()
        self.assertEqual(counts["failed"],2)
    def test_summary(self):
        q=TaskQueue(); q.add("A","p")
        Dispatcher(q,lambda t:"result-A").run_all()
        s=summarize(q); self.assertIn("result-A",s); self.assertIn("done=1",s)
    def test_ready_gating(self):
        q=TaskQueue(); a=q.add("A","p"); q.add("B","p",depends_on=[a.id])
        self.assertEqual([t.title for t in q.ready()],["A"])

if __name__=="__main__": unittest.main()
