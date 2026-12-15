#!/usr/bin/env python3
"""Publish a static preview to an existing Yandex Object Storage bucket."""
import argparse
from jsrefs import script_urls
import datetime as dt
import hashlib
import ipaddress
import json
import mimetypes
from pathlib import Path
import posixpath
import re
import secrets
import subprocess
import sys
import tempfile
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

def yc(args, *cmd):
    flags = ['--profile',args.profile] if args.profile else []
    try:
        p = subprocess.run(['yc','storage',*cmd,*flags,'--retry','0'],capture_output=True,timeout=90)
    except FileNotFoundError:
        raise Stop('Не найден yc. Нужна настроенная Yandex Cloud CLI.')
    except subprocess.TimeoutExpired:
        raise Stop('yc не ответил за 90 с. Проверьте состояние объекта перед повтором.')
    if p.returncode:
        reason = next((w for w in ['PermissionDenied','AccessDenied','Unauthenticated','NotFound','InvalidArgument','deadline exceeded','unknown flag','unknown command'] if w.lower() in p.stderr.decode(errors='replace').lower()),'проверьте профиль, права и сеть')
        raise Stop(f'yc storage {cmd[0]} {cmd[1]} — {reason}.')
    return p.stdout.decode().strip()

def many(v):
    return v if isinstance(v,list) else [v]

def networks(values):
    nets=set()
    for v in values:
        net=ipaddress.ip_network(v,strict=True)
        check(net.prefixlen>0,'Нельзя разрешать весь интернет.')
        nets.add(str(net))
    check(nets,'Укажите корпоративные адреса выхода в интернет через --cidr.')
    return nets

def check_bucket(a, meta):
    check(meta.get('name')==a.bucket,'Имя бакета не подтверждено.')
    flags = meta.get('anonymous_access_flags',meta.get('anonymousAccessFlags',{}))
    check(flags.get('read') is False and flags.get('list') is False, 'Анонимное чтение или листинг включены либо неизвестны.')
    acl=meta.get('acl') or {}
    for grant in acl.get('grants',[]):
        check(grant.get('grant_type',grant.get('grantType'))=='GRANT_TYPE_ACCOUNT','Проверьте ACL бакета. Обнаружен групповой или неизвестный доступ.')
    policy=meta.get('policy') or {}
    if isinstance(policy,str):
        policy=json.loads(policy)
    check(isinstance(policy,dict) and (not policy or 'Statement' in policy),'Не удалось проверить политику бакета.')
    matched=False
    for s in many(policy.get('Statement',[])):
        if s.get('Effect')=='Deny':
            continue
        check(s.get('Effect')=='Allow' and 'Principal' in s and not any(k.startswith('Not') for k in s),'Неизвестный формат политики доступа.')
        p=s['Principal']
        if isinstance(p,dict) and set(p)=={'AWS'} and all(isinstance(x,str) and re.fullmatch('[a-z0-9]{20}',x) for x in many(p['AWS'])):
            continue
        check(a.mode=='vpn' and (p=='*' or p=={'AWS':'*'} or p=={'AWS':['*']}) and many(s.get('Action'))==['s3:GetObject'] and many(s.get('Resource'))==[f'arn:aws:s3:::{a.bucket}/{a.prefix}/*'], 'Политика содержит неподдерживаемое разрешение. Нужен изолированный бакет или проверка администратором.')
        cond = s.get('Condition',{})
        ip=cond.get('IpAddress',cond.get('IPAddress',{}))
        check(set(ip)=={'yc:originip'} and networks(many(ip['yc:originip']))==networks(a.cidr),'Адреса в политике не совпадают с согласованными адресами VPN.')
        matched=True
    check(a.mode!='vpn' or matched,'Нет разрешения на чтение согласованного префикса из корпоративной сети.')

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

def verify_signed(url,host,bucket,key,ttl):
    from urllib.parse import parse_qs
    u=urlsplit(url)
    check(u.scheme=='https' and not u.fragment and
          (u.netloc,unquote(u.path)) in [(host,'/'+bucket+'/'+key),(bucket+'.'+host,'/'+key)],
          'Ссылка указывает на другой объект или окружение.')
    q={k.lower():v[0] for k,v in parse_qs(u.query).items()}
    check(q.get('x-amz-signature') and int(q.get('x-amz-expires',0))==ttl, 'Не удалось подтвердить подпись и срок.')
    start=dt.datetime.strptime(q['x-amz-date'],'%Y%m%dT%H%M%SZ').replace(tzinfo=dt.timezone.utc)
    expiry=start+dt.timedelta(seconds=ttl)
    check(expiry>dt.datetime.now(dt.timezone.utc),'Срок ссылки истёк.')
    return expiry.astimezone().isoformat(timespec='seconds')

def private_host(host):
    check(host and len(host)<254 and re.fullmatch(r'(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,}',host)
          and host not in ('api.cloud.yandex.net','storage.yandexcloud.net')
          and 'preprod' in re.split('[.-]',host),'Укажите проверенный DNS-хост препрода без схемы и порта.')
    return host

def storage_host(a):
    if a.environment=='preprod':
        return private_host(a.storage_host)
    check(a.environment=='production','Явно укажите окружение.')
    return 'storage.yandexcloud.net'

def verify_console(a,files,url):
    host=storage_host(a)
    check(len(files)==1 and a.bucket and re.fullmatch('[a-z0-9][a-z0-9-]{1,61}[a-z0-9]',a.bucket)
          and a.object and re.fullmatch(r'[A-Za-z0-9_-]+\.html',a.object),'Проверьте бакет и имя HTML.')
    expiry=verify_signed(url,host,a.bucket,a.object,3600*a.hours)
    fetch(url.split('?')[0],None,private=True)
    delivery=fetch(url,files['index.html'],download=True)
    return dict(bucket=a.bucket,object=a.object,delivery=delivery,expires=expiry)

def cli(a,files):
    check(a.folder and re.fullmatch('[a-z0-9]{20}',a.folder) and a.bucket and re.fullmatch('[a-z0-9][a-z0-9-]{1,61}[a-z0-9]',a.bucket),'Укажите точные --folder и --bucket без точек.')
    check(a.profile,'Укажите проверенный профиль yc через --profile.')
    def config(key):
        p=subprocess.run(['yc','config','get',key,'--profile',a.profile],capture_output=True,timeout=15)
        check(p.returncode==0,'Проверьте профиль yc.')
        return p.stdout.decode().strip()
    check(config('folder-id')==a.folder,'Каталог профиля yc не совпадает с запрошенным.')
    endpoint=config('endpoint')
    storage=config('storage-endpoint')
    if a.environment=='preprod':
        host=storage_host(a)
        api=private_host(a.api_host)
        check(api!=host and endpoint in (api,api+':443') and storage.rstrip('/') in (host,host+':443','https://'+host,'https://'+host+':443'),'Профиль yc не соответствует указанным хостам препрода.')
    elif a.environment=='production':
        host='storage.yandexcloud.net'
        check(endpoint in ('','api.cloud.yandex.net','api.cloud.yandex.net:443') and storage.rstrip('/') in ('',host,host+':443','https://'+host,'https://'+host+':443'),'Профиль не соответствует публичному Yandex Cloud.')
    else:
        raise Stop('Укажите окружение.')
    meta=json.loads(yc(a,'bucket','get',a.bucket,'--full','--format','json','--folder-id',a.folder))
    check(meta.get('folder_id',meta.get('folderId'))==a.folder,'У бакета другой каталог.')
    check_bucket(a,meta)
    if a.mode=='gateway':
        check(a.gateway and re.fullmatch(r'https://[a-zA-Z0-9.-]+(?:/[a-zA-Z0-9_-]+)*',a.gateway),'Нужен согласованный HTTPS адрес SSO без завершающего слеша.')
    if a.action=='check':
        return {'result':'bucket-checked','mode':a.mode,'environment':a.environment}
    if a.action=='view':
        check(a.mode=='signed' and a.allow_bearer and len(files)==1,
              'Для просмотра нужен один HTML и согласие на доступ по подписанной ссылке.')
        key=a.object
        check(key and re.fullmatch(r'(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.html',key),
              'Укажите точный --object существующего HTML.')
        url=yc(a,'s3','presign','s3://'+a.bucket+'/'+key,'--expires-in',str(a.hours*3600))
        expires=verify_signed(url,host,a.bucket,key,a.hours*3600)
        fetch(url.split('?')[0],None,private=True)
        delivery=fetch(url,files['index.html'])
        return dict(object=key,bucket=a.bucket,mode='signed',delivery=delivery,url=url,expires=expires)
    root=f'{a.prefix}/{a.slug}-{secrets.token_hex(8)}/'
    print(f'Цель s3://{a.bucket}/{root} — при сбое проверьте содержимое до повтора.',file=sys.stderr)
    for name in sorted(files,key=lambda n:n=='index.html'):
        path,mime,_,_=files[name]
        key=root+name
        check(len(key.encode())<=1024,'Слишком длинный ключ.')
        yc(a,'s3api','put-object','--bucket',a.bucket,'--key',key,'--body',str(path),
           '--content-type',mime,'--content-disposition','inline','--cache-control','private, no-store','--storage-class','STANDARD')
    key=root+'index.html'
    base=('https://'+host+'/'+a.bucket+'/' if a.environment=='preprod' else 'https://'+a.bucket+'.'+host+'/')
    result={'object':key,'bucket':a.bucket,'mode':a.mode}
    if a.mode=='signed':
        fetch(base+key,None,private=True)
        url=yc(a,'s3','presign','s3://'+a.bucket+'/'+key,'--expires-in',str(a.hours*3600))
        result['expires']=verify_signed(url,host,a.bucket,key,a.hours*3600)
        result['delivery']=fetch(url,files['index.html'])
    elif a.mode=='vpn':
        for name,item in files.items():
            fetch(base+quote(root+name),item)
        url=base+key
        result['delivery']='inline'
    else:
        url=a.gateway+'/'+key
        for name in files:
            part=quote(root+name)
            fetch(base+part,None,private=True)
            check(fetch(a.gateway+'/'+part,None)=='login','Шлюз не запросил вход для '+name+'. Проверьте доступ до передачи ссылки.')
        result['delivery']='requires-browser-verification'
    return dict(result,url=url)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['plan','check','publish','verify','view'])
    p.add_argument('source',type=Path)
    p.add_argument('--mode',choices=['vpn','gateway','signed'],default='vpn')
    p.add_argument('--environment',choices=['production','preprod'])
    p.add_argument('--api-host')
    p.add_argument('--storage-host')
    p.add_argument('--object')
    p.add_argument('--profile')
    p.add_argument('--folder')
    p.add_argument('--bucket')
    p.add_argument('--gateway')
    p.add_argument('--prefix',default='linkini')
    p.add_argument('--slug',default='demo')
    p.add_argument('--cidr',action='append',default=[])
    p.add_argument('--hours',type=int,choices=range(1,169),default=1,metavar='1..168')
    p.add_argument('--views',type=int,default=100)
    p.add_argument('--allow-bearer',action='store_true',help='Explicitly requested access for anyone with the URL')
    a=p.parse_args()
    check(a.action!='view' or (a.mode=='signed' and a.allow_bearer and a.object),
          'Для view нужны --mode signed --object и --allow-bearer.')
    check(not a.object or a.action in ('view','verify'),'Параметр --object применим к view и verify.')
    check(a.views>=0 and all(re.fullmatch('[a-z0-9][a-z0-9-]{0,47}',s) for s in (a.slug,a.prefix)), 'Проверьте число открытий и имена (a-z, 0-9, дефис).')
    with tempfile.TemporaryDirectory(prefix='linkini-') as d:
        files,total=snapshot(a.source,Path(d))
        if a.mode=='signed':
            check(len(files)==1,'Ссылка действует на один объект. Нужен автономный HTML либо VPN или SSO для всей папки.')
            check(a.action!='publish' or a.allow_bearer,'Требуется явное согласие на доступ по ссылке для любого получателя.')
        if a.action=='plan':
            result=dict(files=list(files),bytes=total,put=len(files),views=a.views,
                        full_load_get=len(files)*a.views,traffic_gib=round(total*a.views/2**30,6),
                        note='Оценка полных открытий без кэша и повторов. Проверки, другие версии и расход аккаунта не учтены.')
        elif a.action=='verify':
            import getpass
            check(sys.stdin.isatty(),'Откройте интерактивный терминал для ввода ссылки.')
            result=verify_console(a,files,getpass.getpass('Подписанная ссылка (ввод скрыт): ').strip())
        else:
            check(a.environment,'Явно укажите --environment production или preprod.')
            result=cli(a,files)
        print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':
    try:
        main()
    except Stop as exc:
        sys.exit('Linkini: '+str(exc))
    except (OSError,ValueError,TypeError,KeyError,AttributeError,subprocess.TimeoutExpired) as exc:
        sys.exit('Linkini: не удалось проверить файл, ответ сервиса или утилиту ('+type(exc).__name__+'). Проверьте состояние до повтора.')
