"""One bounded, offline OCR job. Run only inside the isolated OCR container."""
import csv
import io
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import warnings

from PIL import Image, ImageOps

MAX_TEXT = 12000


class DocumentError(Exception):
    pass


def run(command, timeout=12):
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8',
                                                  'OMP_THREAD_LIMIT': '1', 'HOME': '/tmp'})
    if result.returncode:
        if b'password' in result.stderr.lower():
            raise DocumentError('encrypted')
        raise DocumentError('invalid')
    if len(result.stdout) > 1_000_000:
        raise DocumentError('long')
    return result.stdout.decode('utf-8', errors='replace')


def image_text(path):
    rows = csv.DictReader(io.StringIO(run(['tesseract', str(path), 'stdout', '-l', 'eng', 'tsv'], 20)), delimiter='\t')
    lines, last, uncertain = [], None, False
    for row in rows:
        text = (row.get('text') or '').strip()
        if not text:
            continue
        key = tuple(row.get(k) for k in ('page_num', 'block_num', 'par_num', 'line_num'))
        if key != last:
            lines.append(text)
        else:
            lines[-1] += ' ' + text
        last = key
        uncertain |= float(row['conf']) < 80
        if sum(map(len, lines)) > MAX_TEXT:
            raise DocumentError('long')
    return '\n'.join(lines), uncertain


def extract(raw, kind, directory):
    if kind == 'image':
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as original:
                if original.format not in ('PNG', 'JPEG', 'WEBP') or original.width * original.height > 20_000_000:
                    raise DocumentError('invalid')
                original.load()
                image = ImageOps.exif_transpose(original).convert('RGB')
                image.thumbnail((2800, 4000))
                path = directory / 'image.png'
                image.save(path, format='PNG')
        return image_text(path)
    if kind != 'pdf' or not raw.lstrip().startswith(b'%PDF-'):
        raise DocumentError('invalid')
    path = directory / 'input.pdf'
    path.write_bytes(raw)
    info = run(['pdfinfo', str(path)])
    values = dict(line.split(':', 1) for line in info.splitlines() if ':' in line)
    if values.get('Encrypted', '').strip().lower().startswith('yes'):
        raise DocumentError('encrypted')
    pages = int(values.get('Pages', '0'))
    if pages > 10:
        raise DocumentError('pages')
    if pages < 1:
        raise DocumentError('invalid')
    parts, uncertain = [], False
    for page in range(1, pages + 1):
        text = run(['pdftotext', '-f', str(page), '-l', str(page), '-layout', str(path), '-']).strip()
        if not text:
            output = directory / 'page'
            run(['pdftoppm', '-f', str(page), '-l', str(page), '-singlefile', '-scale-to', '2500',
                 '-png', str(path), str(output)])
            text, low_confidence = image_text(output.with_suffix('.png'))
            output.with_suffix('.png').unlink()
            uncertain |= low_confidence
        parts.append(text)
        if len('\n\n'.join(parts)) > MAX_TEXT:
            raise DocumentError('long')
    return '\n\n'.join(parts), uncertain


def main():
    os.umask(0o077)
    os.nice(10)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (384 * 1024**2, 384 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CPU, (35, 40))
    resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024**2, 32 * 1024**2))
    try:
        raw = sys.stdin.buffer.read(6 * 1024**2 + 1)
        if not raw or len(raw) > 6 * 1024**2:
            raise DocumentError('invalid')
        with tempfile.TemporaryDirectory(prefix='ocr-') as directory:
            text, uncertain = extract(raw, sys.argv[1], Path(directory))
        if not text.strip():
            raise DocumentError('empty')
        if len(text) > MAX_TEXT:
            raise DocumentError('long')
        print(json.dumps({'text': text, 'uncertain': uncertain}))
    except DocumentError as error:
        print(json.dumps({'error': str(error)}))
    except Exception:
        print(json.dumps({'error': 'invalid'}))


if __name__ == '__main__':
    main()
