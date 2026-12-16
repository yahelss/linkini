"""Publish an immutable, self-contained HTML via Yandex Browser. No shell login or signing."""
import argparse, hashlib, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path
from view_console import Console, apple
from static_check import Stop, check, fetch, snapshot
from guard import guard
from object_acl import grant
from dataclasses import dataclass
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


PROFILE = Path.home()/'.config'/'linkini'/'profile.json'
LEGACY = Path(__file__).resolve().parents[1]
FIELDS = {'console','api','storage','folder','bucket','prefix'}


def unique(pairs):
    check(len(pairs)==len(dict(pairs)), 'Повторяющееся поле в настройках.')
    return dict(pairs)


def read_config(path, expected):
    check(not path.is_symlink() and path.is_file() and path.stat().st_size<=1536,
          'Нужен небольшой файл профиля команды без симлинков.')
    obj=json.loads(path.read_text(encoding='utf-8'),object_pairs_hook=unique)
    check(isinstance(obj,dict) and set(obj)==expected and
          all(isinstance(s,str) for s in obj.values()),'Неверный профиль. Не добавляйте ключи и пароли.')
    return obj


def legacy_pair(folder):
    return {**read_config(folder/'team.json',FIELDS-{'prefix'}),
            **read_config(folder/'view.json',{'prefix'})}


def validate(obj):
    scope=obj['prefix']
    check(re.fullmatch('linkini-view-[a-f0-9]{20}-',scope),'Неверный префикс.')
    t=Target(**{k:obj[k] for k in FIELDS-{'prefix'}})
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
    return t,scope


def settings():
    if PROFILE.exists() or PROFILE.is_symlink():
        return validate(read_config(PROFILE,FIELDS))
    if (LEGACY/'view.json').exists():
        return validate(legacy_pair(LEGACY))
    raise Stop('Нет командного профиля. Установите файл настроек с внутренней страницы команды.')


def configure(obj):
    validate(obj)
    check(not PROFILE.parent.is_symlink() and not PROFILE.is_symlink(),'Путь профиля не должен быть ссылкой.')
    PROFILE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    data=json.dumps(obj,sort_keys=True,ensure_ascii=True)+'\n'
    if PROFILE.exists():
        check(read_config(PROFILE,FIELDS)==obj,'Сохранён другой профиль. Настройки не изменены.')
        return
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=PROFILE.parent,delete=False) as pending:
        pending.write(data)
    try:
        os.link(pending.name,PROFILE)
    finally:
        os.unlink(pending.name)


def source(root):
    paths=[]
    for parent in (root,root/'outputs',root/'dist',root/'build'):
        if not parent.is_dir() or parent.is_symlink():continue
        for f in parent.glob('*.html'):
            if f.is_file() and not f.is_symlink() and not f.name.startswith('.'):
                paths.append(f)
    check(len(paths)==1,'Уточните один итоговый HTML из текущей задачи.')
    return paths[0]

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
        target,scope=settings()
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
    group.add_argument('--configure',type=Path,metavar='FILE')
    group.add_argument('--migrate',type=Path,metavar='OLD_SKILL_DIR')
    group.add_argument('--profile-check',action='store_true')
    args=parser.parse_args()
    if args.configure or args.migrate or args.profile_check:
        check(not args.html,'Настройка выполняется отдельно от публикации.')
        if args.configure:configure(read_config(args.configure,FIELDS))
        if args.migrate:configure(legacy_pair(args.migrate))
        settings()
        print('OK')
        return
    result=share(args.html or source(Path.cwd()),args.local,args.check)
    if args.copy:
        check(subprocess.run(['pbcopy'],input=result.encode(),timeout=8).returncode==0,'Ссылка не скопирована.')
    else:print(result)

if __name__=='__main__':
    try:main()
    except Stop as e:sys.exit('Linkini: '+str(e))
    except Exception:sys.exit('Linkini: проверка не завершена. Проверьте HTML, вход и доступность препрода.')
