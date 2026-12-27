#!/usr/bin/env python3
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / '.version_cache.json'


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True)


def check_versions():
    print('Checking upstream versions with nvchecker')
    logs = output('nvchecker', '-c', '.nvchecker.toml', '--logger', 'json')
    versions = {}
    for line in logs.splitlines():
        event = json.loads(line)
        if event.get('logger_name') == 'nvchecker.core' and event.get('version'):
            versions[event['name']] = event['version']

    def version(name, pattern):
        value = versions.get(name, '')
        match = re.fullmatch(pattern, value)
        if not match:
            raise ValueError(f'Missing or unexpected {name} version: {value!r}')
        return match[1]

    semver = r'v?([0-9]+\.[0-9]+\.[0-9]+)'
    return {
        'llama_cpp': {
            'semver': version('llama.cpp-semver', semver),
            'version': version('llama.cpp', r'b?([0-9]+)'),
        },
        'ggml': {'version': version('ggml', semver)},
        'stable_diffusion_cpp': {
            'version': version('stable-diffusion.cpp', r'master-([0-9]+)-[0-9a-f]+'),
            'tag': versions['stable-diffusion.cpp'],
        },
        'sdcpp_webui': {'commit': version('sdcpp-webui', r'([0-9a-f]{40})')},
    }


def sha256_url(url):
    print(f'Downloading {url}')
    with urlopen(url, timeout=60) as archive:
        return hashlib.file_digest(archive, 'sha256').hexdigest()


def update_checksums(old, new):
    llama = new['llama_cpp']
    changes = []
    if old.get('llama_cpp', {}).get('semver') != llama['semver']:
        changes.append(f"llama.cpp-semver v{llama['semver']}")

    sources = [
        ('llama_cpp', 'ggml-org/llama.cpp', 'version', 'b'),
        ('ggml', 'ggml-org/ggml', 'version', 'v'),
        ('stable_diffusion_cpp', 'leejet/stable-diffusion.cpp', 'tag', ''),
        ('sdcpp_webui', 'leejet/sdcpp-webui', 'commit', ''),
    ]
    for key, repo, field, prefix in sources:
        previous = old.get(key, {})
        current = new[key]
        if previous.get(field) == current[field] and previous.get('sha256sum'):
            current['sha256sum'] = previous['sha256sum']
            continue

        ref = prefix + current[field]
        label = ref[:12] if field == 'commit' else ref
        changes.append(f"{repo.split('/')[-1]} {label}")
        if field != 'commit':
            ref = 'refs/tags/' + ref
        url = f'https://github.com/{repo}/archive/{ref}.tar.gz'
        current['sha256sum'] = sha256_url(url)

    build = llama['version']
    ui = old.get('llama_ui', {})
    if old.get('llama_cpp', {}).get('version') != build or not ui.get('sha256sum'):
        url = f'https://huggingface.co/buckets/ggml-org/llama-ui/resolve/b{build}/dist.tar.gz'
        ui = {'sha256sum': sha256_url(url)}
        changes.append(f'llama-ui b{build}')
    new['llama_ui'] = ui
    return changes


def package_version(content):
    # Let Bash expand the PKGBUILD's pkgver expression.
    script = content + '\nprintf "%s %s" "$pkgver" "$pkgrel"\n'
    return output('bash', '--noprofile', '--norc', '-ec', script).split()


def update_pkgbuild(content, values):
    def replace(match):
        name = match[1]
        return f'{name}={values[name]}' if name in values else match[0]

    updated = re.sub(r'^(_\w+)=.*$', replace, content, flags=re.MULTILINE)
    if updated == content:
        return content

    before, release = package_version(content)
    after, _ = package_version(updated)
    release = 1 if before != after else int(release) + 1
    return re.sub(r'^pkgrel=.*$', f'pkgrel={release}', updated, count=1, flags=re.MULTILINE)


def main():
    status = output('git', 'status', '--porcelain', '--untracked-files=all')
    if status:
        sys.exit(f'Commit or stash working tree changes before updating:\n{status}')

    old = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    new = check_versions()
    changes = update_checksums(old, new)
    if not changes:
        print('No version updates found.')
        return

    values = {
        f'_{component}_{field}': value
        for component, fields in new.items()
        for field, value in fields.items()
        if old.get(component, {}) != fields
    }
    edits = {CACHE: json.dumps(new, indent=2) + '\n'}
    for path in sorted(ROOT.rglob('PKGBUILD')):
        content = path.read_text()
        updated = update_pkgbuild(content, values)
        if updated != content:
            edits[path] = updated

    for path, content in edits.items():
        path.write_text(content)
    subprocess.run(['git', 'add', '--', *edits], cwd=ROOT, check=True)
    message = 'update to ' + ', '.join(changes)
    subprocess.run(['git', 'commit', '-m', message, '--', *edits], cwd=ROOT, check=True)
    print('Regenerate .SRCINFO in each AUR package directory before publishing.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f'Error: {error}')
