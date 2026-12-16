#!/usr/bin/env python3
"""Publish a static preview to an existing Yandex Object Storage bucket."""
from jsrefs import script_urls
import hashlib
import json
import mimetypes
from pathlib import Path
import posixpath
import re
import subprocess
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urlsplit

MIME = {'.html':'text/html; charset=utf-8', '.css':'text/css; charset=utf-8',
        '.js':'text/javascript; charset=utf-8', '.mjs':'text/javascript; charset=utf-8',
        '.json':'application/json', '.webmanifest':'application/manifest+json',
        '.wasm':'application/wasm', '.woff2':'font/woff2', '.woff':'font/woff',
        '.svg':'image/svg+xml', '.avif':'image/avif', '.webp':'image/webp',
        '.ico':'image/x-icon', '.vtt':'text/vtt', '.glb':'model/gltf-binary',
        '.gltf':'model/gltf+json', '.otf':'font/otf', '.ttf':'font/ttf'}
for ext in 'png jpg jpeg gif apng bmp mp3 wav ogg mp4 webm m4a mov'.split():
    MIME['.'+ext] = mimetypes.guess_type('a.'+ext)[0] or 'application/octet-stream'
SENSITIVE = re.compile(rb'-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|(?:AKIA|ASIA)[A-Z0-9]{16}\b|\by0_[\w-]{30,}|\bYCAJ[\w-]{30,}|\bAQVN[\w-]{30,}|(?:aws_secret_access_key|client_secret|api[_-]?key|password)["\x27]?\s*[:=]\s*["\x27][^"\x27\s]{12,}|[?&]x-amz-signature=[a-f0-9]{32,}', re.I)
MAX_BYTES = 256 * 1024**2
class Stop(Exception):
    pass

def check(ok, reason):
    if not ok:
        raise Stop(reason)

def refs_css(value):
    return [a or b for a,b in re.findall(r'''(?:url\(\s*["']?([^"')]+)["']?\s*\)|@import\s+["']([^"']+)["'])''', value, re.I)]

class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []
        self.scripts = []
        self.script = False
        self.style = False
    def handle_starttag(self, tag, attributes):
        attr = dict(attributes)
        if tag=='script':
            self.script=attr.get('type','').lower().split(';')[0] in ('','text/javascript','module','application/javascript')
        for k,v in attributes:
            if v and k.startswith('on'):
                self.scripts.append(v)
        if tag == 'style':
            self.style = True
        if tag == 'base':
            check(attr.get('href','./') in ('','.', './'), 'Уберите абсолютный <base> или соберите с base="./".')
        for field in {'src','poster'} | ({'data'} if tag=='object' else set()) | ({'href'} if tag in ('link','image','use','a') else set()):
            val = attr.get(field)
            if val and not (tag=='a' and re.match(r'^(https?:|mailto:|tel:|//)',val,re.I)):
                self.refs.append(val)
        if attr.get('style'):
            self.refs.extend(refs_css(attr['style']))
        if attr.get('srcset') and 'data:' not in attr['srcset']:
            self.refs.extend(s.split()[0] for s in attr['srcset'].split(',') if s.strip())
    def handle_endtag(self, tag):
        if tag=='script':
            self.script=False
        if tag == 'style':
            self.style = False
    def handle_data(self, value):
        if self.script:
            self.scripts.append(value)
        if self.style:
            self.refs.extend(refs_css(value))

def validate_refs(file, data, names):
    scripts=[]
    if file.lower().endswith(('.js','.mjs')):
        scripts=[data]
        refs=[]
    elif file.lower().endswith('.css'):
        refs = refs_css(data)
    else:
        html = Links()
        html.feed(data)
        html.close()
        refs = html.refs
        scripts=html.scripts
    for script in scripts:
        for kind,ref in script_urls(script):
            check(kind!='unknown',f'{file}: динамический адрес {ref} не проверен. Используйте явный локальный путь или соберите автономный HTML.')
            if kind=='module' and not ref.startswith(('./','../','/','data:')) and ':' not in ref:
                raise Stop(f'{file}: нужен собранный модуль с относительным путём.')
            base='index.html' if kind=='document' and file.lower().endswith(('.js','.mjs')) else file
            validate_url(base,ref,names)
    for ref in set(refs):
        validate_url(file,ref,names)

def validate_url(file,ref,names):
    ref = ref.strip()
    if not ref or ref.lower().startswith(('data:','#','%23')):
        return
    u = urlsplit(ref)
    check(not u.scheme and not u.netloc, f'{file} подключает внешний ресурс. Соберите его локально.')
    path = unquote(u.path)
    check(not path.startswith('/') and '\\' not in path, f'{file} ссылается на корень. Нужна сборка с относительными путями (base="./").')
    if path:
        target = posixpath.normpath(posixpath.join(posixpath.dirname(file),path))
        check(target in names, f'В сборке отсутствует ресурс {target[:120]!r}. Выберите папку dist или автономный HTML.')

def snapshot(source, dest):
    check(not source.is_symlink() and source.exists(), 'Нужен существующий HTML или каталог сборки без симлинков.')
    files = {}
    total = 0
    def add(src, name):
        nonlocal total
        check(not src.is_symlink() and src.is_file(), f'Недопустимый файл {name!r}.')
        check(not re.search(r'[\\\x00-\x1f\x7f?#%]', name), f'Переименуйте файл {name!r}.')
        ext = src.suffix.lower()
        check(ext in MIME and src.name.lower() not in ('package.json','package-lock.json','credentials.json','secrets.json','tsconfig.json','service-account.json','key.json','config.local.json'), f'Лишний файл {name!r}. Выберите чистую сборку.')
        check(len(files)<1500 and total+src.stat().st_size<=MAX_BYTES,'Размер превышает 256 МиБ или 1500 файлов. Выделите только файлы прототипа.')
        data = src.read_bytes()
        total += len(data)
        check(total<=MAX_BYTES, 'Размер вырос во время подготовки.')
        if ext in ('.html','.css','.js','.mjs','.json','.svg','.webmanifest','.gltf'):
            check(not SENSITIVE.search(data), f'Возможный секрет в {name!r}. Остановлено до проверки.')
            check(not re.search(rb'(?:/\*|//)[#@]\s*sourceMappingURL=data:',data), f'{name} содержит встроенную карту исходников.')
        if ext == '.html':
            check(re.search(rb'<(?:!doctype\s+html|html|body|div|main|head|script|h1)\b',data,re.I), f'{name} не похож на HTML.')
        path = dest/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data)
        files[name]=(path,MIME[ext],len(data),hashlib.sha256(data).hexdigest())
    if source.is_file():
        check(source.suffix.lower()=='.html', 'Для одного файла нужен .html.')
        add(source, 'index.html')
    else:
        check((source/'index.html').is_file(), 'В каталоге нужен index.html.')
        def visit(folder):
            for src in sorted(folder.iterdir()):
                name=src.relative_to(source).as_posix()
                if src.name == '.DS_Store':
                    continue
                check(not src.is_symlink() and not src.name.startswith('.') and src.name.lower() not in ('node_modules','src','tests','coverage','work','checks'), f'Посторонний путь {name!r}. Выберите чистую папку сборки.')
                if src.is_dir():
                    visit(src)
                else:
                    add(src,name)
        visit(source)
    for name,(path,*_) in files.items():
        if name.lower().endswith(('.html','.css','.js','.mjs')):
            validate_refs(name,path.read_text(encoding='utf-8-sig'),files)
    return files,total

def fetch(url, item, *, private=False, download=False):
    check(not re.search(r'[\s"\\]',url) and url.startswith('https://'),'Некорректный адрес HTTPS.')
    # Keep signed URLs out of the process list and never follow a redirect with credentials.
    cmd=['curl','-q','-s','--proto','=https','--max-time','60','--max-filesize',str(MAX_BYTES),
         '--suppress-connect-headers','-i','--config','-']
    res=subprocess.run(cmd,input=('url = "'+url+'"\n').encode(),capture_output=True,timeout=65)
    check(res.returncode==0, f'Проверка HTTPS не удалась (curl {res.returncode}). Проверьте VPN и доверенные сертификаты.')
    h,sep,body=res.stdout.partition(b'\r\n\r\n')
    status=h.splitlines()[0].split()[1] if sep else b'unknown'
    if private:
        check(status in (b'401',b'403'),'Закрытый доступ не подтверждён без подписи.')
        return
    if status in (b'301',b'302',b'303',b'307',b'308',b'401',b'403') and item is None:
        return 'login'
    check(status==b'200',f'GET вернул HTTP {status.decode()}.')
    if item is None:
        return 'open'
    headers={k.lower().strip():v.strip().lower() for k,v in (line.split(b':',1) for line in h.splitlines() if b':' in line)}
    check(headers.get(b'content-type',b'').split(b';')[0]==item[1].split(';')[0].encode(),'Сервер вернул неверный MIME-тип.')
    check(hashlib.sha256(body).hexdigest()==item[3],'Байты по ссылке отличаются от локальной сборки.')
    if b'attachment' in headers.get(b'content-disposition',b''):
        check(download,'Сервер принудительно скачивает файл. Просмотр не подтверждён.')
        return 'download'
    return 'inline'

