"""Optional loopback-only Chinese embedding provider and real semantic-cache check.

Uses pre-cached BAAI/bge-small-zh-v1.5 safetensors; never downloads on startup.
Run in .venv-vision. No text or credentials are logged or retained.
"""

import argparse
import hashlib
import json
import sys
import threading
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.voice_cache import EmbeddingClient, VoiceCache, normalize


def make_server(model_dir, port):
    import torch
    from transformers import AutoModel, AutoTokenizer

    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(
        model_dir, local_files_only=True, trust_remote_code=False
    )
    model = AutoModel.from_pretrained(
        model_dir, local_files_only=True, trust_remote_code=False, use_safetensors=True
    ).eval()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/embeddings":
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16384:
                self.send_error(413)
                return
            try:
                request = json.loads(self.rfile.read(size))
                text = request.get("input")
                if (
                    request.get("model") != "bge-small-zh-v1.5"
                    or not isinstance(text, str)
                    or not 0 < len(text) <= 4000
                ):
                    raise ValueError("Invalid request")
                with lock, torch.inference_mode():
                    tokens = tokenizer([text], return_tensors="pt", truncation=True, max_length=128)
                    vector = torch.nn.functional.normalize(model(**tokens)[0][:, 0], p=2, dim=1)[
                        0
                    ].tolist()
                body = json.dumps({"data": [{"embedding": vector}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ValueError, KeyError, TypeError):
                self.send_error(400)

        def log_message(self, *_):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def check(server, model_dir):
    worker = threading.Thread(target=server.serve_forever)
    worker.start()
    configuration = lambda: {
        "voice": {
            "semanticCacheEnabled": True,
            "embedding": {
                "baseUrl": "http://127.0.0.1:" + str(server.server_port),
                "model": "bge-small-zh-v1.5",
            },
        }
    }
    embed = EmbeddingClient(configuration)
    try:
        first = "查询设备状态"
        second = "设备状态查询"
        lexical = SequenceMatcher(None, normalize(first), normalize(second)).ratio()
        assert lexical < 0.75
        a, b = embed(first), embed(second)
        similarity = sum(x * y for x, y in zip(a, b))
        cache = VoiceCache()
        cache.put("scope", first, "authorized read-only answer", [b"pcm"], vector=a)
        hit = cache.get("scope", second, embed)
        assert hit is not None and cache.hits["semantic"] == 1, f"No semantic hit: {similarity}"
        assert cache.get("different-user-or-device-state", second, embed) is None
        weights = Path(model_dir) / "model.safetensors"
        print(
            json.dumps(
                {
                    "realSemanticCache": "passed",
                    "model": "BAAI/bge-small-zh-v1.5",
                    "modelSha256": hashlib.sha256(weights.read_bytes()).hexdigest(),
                    "dimensions": len(a),
                    "lexicalSimilarity": lexical,
                    "cosineSimilarity": similarity,
                    "semanticThreshold": 0.9,
                    "requiredMargin": 0.03,
                    "crossScopeRejected": True,
                    "operatorConfigModified": False,
                    "inputTextPersisted": False,
                }
            )
        )
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-dir",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "models/embeddings/bge-small-zh-v1.5",
    )
    parser.add_argument("--port", type=int, default=3022)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    server = make_server(args.model_dir, 0 if args.check else args.port)
    if args.check:
        check(server, args.model_dir)
    else:
        print(
            json.dumps(
                {
                    "ready": True,
                    "host": "127.0.0.1",
                    "port": server.server_port,
                    "model": "bge-small-zh-v1.5",
                }
            ),
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
