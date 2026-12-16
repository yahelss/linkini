"""Publish an immutable, self-contained HTML via Yandex Browser. No shell login or signing."""
import argparse, hashlib, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path
from view_console import Console, apple
from static_check import Stop, check, fetch, snapshot
from guard import guard
from object_acl import grant
from dataclasses import dataclass
# The only configuration is next to the installed skill, never in the project.
CONFIG = Path(__file__).resolve().parents[1] / 'team.json'


@dataclass(frozen=True)
class Target:
    console: str
    api: str
    storage: str
    folder: str
    bucket: str

    @property
    def base(self):
        return f'https://{self.console}/folders/{self.folder}/storage/buckets/{self.bucket}'


def load_target():
    check(CONFIG.is_file() and not CONFIG.is_symlink(),
          'Нет командного профиля. Установите командный ZIP или используйте обычный режим yc.')
    check(CONFIG.stat().st_size <= 1024, 'Проверьте файл назначения команды.')
    def fields(pairs):
        check(len(pairs) == len(dict(pairs)), 'Повторяющееся поле в настройках.')
        return dict(pairs)
    v = json.loads(CONFIG.read_text(encoding='utf-8'), object_pairs_hook=fields)
    check(isinstance(v,dict) and set(v)==set(Target.__annotations__) and
          all(isinstance(s,str) for s in v.values()), 'Недопустимые поля в профиле команды.')
    t = Target(**v)
    check(re.fullmatch(r'[a-z0-9]{20}', t.folder) and
          re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]', t.bucket),
          'Неверное назначение команды.')
    for host, role, suffix in [(t.console,'console','.yandex.cloud'),
                               (t.storage,'storage','.yandex.net'),
                               (t.api.removesuffix(':443'),'api','.yandex.net')]:
        check(len(host)<254 and re.fullmatch(r'[a-z0-9]+(?:[.-][a-z0-9]+)+',host)
              and host.endswith(suffix) and 'preprod' in re.split('[.-]',host)
              and re.split('[.-]',host)[0]==role,
              'Неподдерживаемый адрес препрода.')
    check(t.api.endswith(':443'), 'Укажите порт 443 для API.')
    return t


def source(root):
    paths=[]
    for parent in (root,root/'outputs',root/'dist',root/'build'):
        if not parent.is_dir() or parent.is_symlink():continue
        for f in parent.glob('*.html'):
            if f.is_file() and not f.is_symlink() and not f.name.startswith('.'):
                paths.append(f)
    check(len(paths)==1,'Уточните один итоговый HTML из текущей задачи.')
    return paths[0]

def prefix():
    p=CONFIG.with_name('view.json')
    check(p.is_file() and not p.is_symlink() and p.stat().st_size<256,'Нет настроек постоянной ссылки.')
    value=json.loads(p.read_bytes())
    check(set(value)=={'prefix'} and re.fullmatch(r'linkini-view-[a-f0-9]{20}-',value['prefix']),'Неверный префикс.')
    return value['prefix']

def expect_policy(c,scope):
    for _ in range(45):
        try:
            if c.js("return location.pathname.endsWith('/settings') && !!document.querySelector('input[value=private]')")=='true': break
        except Stop: pass
        time.sleep(1)
    else: raise Stop('Проверьте вход в консоль препрода в Яндекс Браузере и доступ к бакету.')
    check(c.js("""return document.querySelectorAll('input:checked[value=private]').length===3 &&
        !!document.querySelector('input:checked[value=STANDARD]')""")=='true','Проверьте закрытые настройки бакета и стандартный класс.')
    c.goto('/security?tab=policy')
    time.sleep(2)
    c.wait("return location.search.includes('tab=policy') && document.body.innerText.includes('Настройте политику доступа для бакета')",35)
    c.goto('')
    time.sleep(2)
    c.wait("""return !location.hash&&[...new URL(location.href).searchParams.keys()].every(k=>k==="versionsDisplay")&&location.origin+location.pathname==="""+json.dumps(c.base)+"""&& !!document.querySelector('input[type=file][data-qa=qa-file-input]')""",45)

    c.wait("return !!document.querySelector('table') && !document.querySelector('.error-page')",30)

def close(c):
    try:
        apple(f'''tell application "Yandex"
set w to window id {c.window}
if (count of tabs of w) is 1 and (URL of active tab of w) starts with "{c.base}" then close w
end tell''')
    except (Stop,subprocess.TimeoutExpired):pass

def status(url):
    # No URL in process arguments. No redirects, cookies, .curlrc or auth headers.
    check(re.fullmatch(r'https://[a-z0-9.-]+/[a-z0-9/.-]*',url),'Неверный адрес.')
    p=subprocess.run(['curl','-q','-s','--proto','=https','--max-time','20','-I','-o','/dev/null','-w','%{http_code}','--config','-'],
                     input=('url = "'+url+'"\n').encode(),capture_output=True,timeout=24)
    check(p.returncode==0,'Проверьте соединение с препродом.')
    return p.stdout.decode().strip()

def prepare(path,tmp):
    check(path.is_file() and not path.is_symlink() and path.suffix.lower()=='.html','Нужен один автономный HTML.')
    try: files,_=snapshot(path,tmp)
    except Stop: raise Stop('HTML не прошёл проверку автономности и секретов. Проверьте ресурсы, исходные карты и данные доступа.') from None
    item=files['index.html']
    guard(item[0].read_bytes())
    return item

def address(t,scope,item):
    name=scope+item[3]+'.html'
    return name,'https://'+t.bucket+'.'+t.storage+'/'+name

def share(path,local=False,check_only=False):
    with tempfile.TemporaryDirectory(prefix='linkini-') as tmp:
        item=prepare(path,Path(tmp))
        if local:return 'OK'
        target=load_target()
        scope=prefix()
        name,url=address(target,scope,item)
        root=url.rsplit('/',1)[0]+'/'
        check(status(root) in ('401','403'),'Не подтверждён запрет просмотра списка.')
        c=Console(target)
        try:
            expect_policy(c,scope)
            code=status(url)
            if code=='200':
                check(fetch(url,item)=='inline','Просмотр не подтверждён.')
                return 'OK' if check_only else url
            check(code=='404','Объект уже существует и закрыт либо доступ запрещён. Перезапись и изменение доступа отменены.')
            if check_only:return 'READY'
            check(c.js('return !location.hash&&[...new URL(location.href).searchParams.keys()].every(k=>k==="versionsDisplay")&&location.origin+location.pathname==='+json.dumps(c.base)+'&&!document.body.innerText.includes('+json.dumps(name)+')')=='true','Объект уже существует или адрес изменился.')
            c.upload(name,item[0].read_bytes())
            check(status(url)=='403','Не подтверждён закрытый доступ к новому объекту.')
            grant(c,name)
            for _ in range(8):
                if status(url)=='200':break
                time.sleep(.6)
            check(fetch(url,item)=='inline','Просмотр не подтверждён.')
            check(status(root) in ('401','403'),'Не подтверждён запрет просмотра списка.')
            return url
        finally:close(c)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('html',nargs='?',type=Path)
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--local',action='store_true')
    group.add_argument('--check',action='store_true')
    group.add_argument('--copy',action='store_true')
    args=parser.parse_args()
    result=share(args.html or source(Path.cwd()),args.local,args.check)
    if args.copy:
        check(subprocess.run(['pbcopy'],input=result.encode(),timeout=8).returncode==0,'Ссылка не скопирована.')
    else:print(result)

if __name__=='__main__':
    try:main()
    except Stop as e:sys.exit('Linkini: '+str(e))
    except Exception:sys.exit('Linkini: проверка не завершена. Проверьте HTML, вход и доступность препрода.')
