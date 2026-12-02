"""Package only source, deployment configuration, tests and run instructions."""

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / 'release' / '安居边缘AI-最终源码-20261202.zip'
DIRS = {'device_agent', 'demo_frontend', 'apps', 'config', 'deploy', 'examples',
        'knowledge', 'models', '.agents', '.vscode', 'scripts', 'tests', 'notes',
        'evidence', '开发指南', 'output'}
SKIP = {'__pycache__', '.git', '.cache', '.pytest_cache', '.ruff_cache',
        'node_modules', '.venv', '.venv-vision', '.device_agent'}
ROOT_FILES = {'README.md', '配置与验收清单.md', '项目整体说明.md', '验收对照.md', '源码运行说明.md', 'pyproject.toml', 'uv.lock',
              'package.json', 'bun.lock', 'tsconfig.json', 'biome.json',
              'requirements-mqtt.txt', 'requirements-vision.txt', '.dockerignore', '.gitignore'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=DEST)
    dest = parser.parse_args().output.resolve()
    paths = []
    for path in ROOT.rglob('*'):
        relative = path.relative_to(ROOT)
        if not path.is_file() or path.is_symlink() or any(p in SKIP for p in relative.parts):
            continue
        if path.name.startswith(('~$', '.DS_Store', '.env')) or path.suffix in {'.pyc', '.db', '.sqlite', '.sqlite3', '.log', '.pem', '.key'}:
            continue
        if (len(relative.parts) == 1 and (path.name in ROOT_FILES or path.suffix == '.py')) or relative.parts[0] in DIRS:
            paths.append(path)
    secrets = []
    env = ROOT / '.env'
    if env.exists():
        for line in env.read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                key, value = line.split('=', 1)
                value = value.strip().strip('\"\'')
                if len(value) >= 12 and any(t in key.upper() for t in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD')):
                    secrets.append(value.encode())
    manifest = {}
    for path in sorted(paths):
        content = path.read_bytes()
        if any(secret in content for secret in secrets):
            raise RuntimeError('Local credential found in candidate: ' + str(path.relative_to(ROOT)))
        manifest[str(path.relative_to(ROOT))] = hashlib.sha256(content).hexdigest()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(paths):
            archive.write(path, '安居边缘AI/' + str(path.relative_to(ROOT)))
        archive.writestr('安居边缘AI/提交文件校验.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    with zipfile.ZipFile(dest) as archive:
        assert archive.testzip() is None
        for name, digest in manifest.items():
            assert hashlib.sha256(archive.read('安居边缘AI/' + name)).hexdigest() == digest
    (ROOT / '提交文件校验.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    dest.with_suffix('.zip.sha256').write_text(digest + '  ' + dest.name + '\n')
    print(json.dumps({'archive': str(dest), 'files': len(paths), 'bytes': dest.stat().st_size,
                      'sha256': digest, 'localCredentialScan': 'passed'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
