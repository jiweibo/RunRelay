import gzip
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/vllm/vllm.sh"


@unittest.skipUnless(sys.platform.startswith("linux"), "vLLM example uses Linux setsid and GNU coreutils")
class VllmArtifactTests(unittest.TestCase):
    def test_profile_publishes_summary_and_trace_without_copying_trace_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bin_dir = root / "bin"
            artifacts = root / "artifacts"
            diagnostics = root / "diagnostics"
            for path in (bin_dir, artifacts, diagnostics):
                path.mkdir()

            def program(name, body):
                path = bin_dir / name
                path.write_text("#!" + sys.executable + "\n" + textwrap.dedent(body))
                path.chmod(0o755)

            program("vllm", """
                import gzip, json, sys, time
                from pathlib import Path
                args = sys.argv
                def option(name):
                    return args[args.index(name) + 1]
                if args[1] == "serve":
                    directory = Path(json.loads(option("--profiler-config"))["torch_profiler_dir"])
                    (directory / "rank 0").mkdir()
                    (directory / "rank 0/gpu.json.gz").write_bytes(gzip.compress(b'{"traceEvents":[]}'))
                    Path("model-name").write_text(option("--served-model-name"))
                    time.sleep(30)
                else:
                    result = {"completed": int(option("--num-prompts")), "output_throughput": 12}
                    (Path(option("--result-dir")) / option("--result-filename")).write_text(json.dumps(result))
            """)
            program("curl", """
                import json, sys, time
                from pathlib import Path
                if any(arg.endswith("/models") for arg in sys.argv):
                    for _ in range(100):
                        if Path("model-name").exists():
                            break
                        time.sleep(.01)
                    print(json.dumps({"data": [{"id": Path("model-name").read_text()}]}))
            """)
            program("trace_processor_shell", """
                import gzip, json, sys
                with gzip.open(sys.argv[-1]) as f:
                    assert json.load(f) == {"traceEvents":[]}
                print("test hotspot")
            """)
            env = {**os.environ, "MODEL_DIR": "/fixture/model", "PATH": str(bin_dir) + ":" + os.environ["PATH"],
                   "RUNRELAY_ARTIFACTS_DIR": str(artifacts), "RUNRELAY_DIAGNOSTICS_DIR": str(diagnostics)}
            result = subprocess.run(["bash", str(EXAMPLE), "profile"], cwd=root, env=env,
                                    timeout=20, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            raw, = artifacts.glob(".vllm-profile.*")
            published = artifacts / "vllm"
            trace = "traces/rank 0/gpu.json.gz"
            self.assertEqual(gzip.decompress((published / trace).read_bytes()), b'{"traceEvents":[]}')
            self.assertTrue((raw / trace).samefile(published / trace))
            self.assertIn("Trace: vllm/" + trace, (published / "hotspots.log").read_text())
            self.assertIn("test hotspot", (diagnostics / "hotspots.log").read_text())
            self.assertTrue((published / "measure.json").is_file())
            self.assertFalse((published / "server.log").exists())
