"""Trusted unittest harness. Structured results, not stdout matching."""
import json, pathlib, sys, unittest

def main():
    root=pathlib.Path(sys.argv[1]).resolve(); output=pathlib.Path(sys.argv[2]); sys.path.insert(0,str(root))
    start=root/'tests' if (root/'tests').is_dir() else root
    suite=unittest.defaultTestLoader.discover(str(start))
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    count=result.testsRun-len(result.skipped)
    output.write_text(json.dumps({'test_count':count,'passed':result.wasSuccessful() and count>0,'skipped':len(result.skipped)}),encoding='utf-8')
    return 0 if result.wasSuccessful() and count>0 else 1
if __name__=='__main__': raise SystemExit(main())
