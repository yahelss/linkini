"""Publish a single HTML through a configured team console on macOS."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from linkini import Stop, check, snapshot, verify_console
from browser import Console, apple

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

def start(c):
    # A newly created window initially reports about:blank. Do not send any
    # shell command until the exact bucket settings URL is visible.
    for _ in range(180):
        if apple(f'''tell application "Yandex"
return ((URL of active tab of window id {c.window}) starts with "{c.base}/settings")
end tell''')=='true':
            break
        time.sleep(.5)
    else:
        raise Stop('Войдите в консоль препрода в Яндекс Браузере и повторите публикацию.')
    c.confirm_private()
    c.wait("""const b=document.querySelector('[data-qa=cloud-shell-toggle]');if(!b)return '';if(!document.querySelector('.xterm'))b.click();return 'opened'""")
    c.wait("return !![...document.querySelectorAll('.xterm-helper-textarea')].find(e=>e.offsetWidth>0)",60)

def keyboard(c,event):
    return apple(f'''tell application "Yandex"
set w to window id {c.window}
set index of w to 1
activate
delay 0.55
if (id of front window as text) is not "{c.window}" then error "window"
set t to active tab of w
if (URL of t) is not "{c.base}" and (URL of t) does not start with "{c.base}?" then error "target"
set focused to execute t javascript "[...document.querySelectorAll('.xterm-helper-textarea')].find(e=>e.offsetWidth>0).focus();document.activeElement.classList.contains('xterm-helper-textarea')?'focused':'not'"
if focused is not "focused" then error "focus"
end tell
tell application "System Events"
if not (frontmost of process "Yandex") then error "front"
tell process "Yandex" to {event}
end tell''')

def paste(c,line):
    check('\n' not in line and '\r' not in line,'Нужна одна команда.')
    check(c.js("""const t=[...document.querySelectorAll('.xterm-helper-textarea')].find(e=>e.offsetWidth>0);
if(!t||location.origin+location.pathname!=="""+json.dumps(c.base)+""")return 'missing';
t.focus();const data=new DataTransfer();data.setData('text/plain',"""+json.dumps(line)+""");
t.dispatchEvent(new ClipboardEvent('paste',{clipboardData:data,bubbles:true,cancelable:true}));return 'pasted'""")=='pasted','Проверьте вход в препрод.')
    time.sleep(.65)
    for attempt in range(3):
        try:
            keyboard(c,'key code 36')
            break
        except Stop:
            if attempt==2:raise
            time.sleep(.9)

def current_result(c, prefix=None):
    """Filter the terminal selection in its own tab. Never copy history to macOS."""
    check(prefix is None or re.fullmatch('LN[A-F0-9]{14}',prefix), 'Неверный маркер.')
    keyboard(c,'key code 0 using command down')
    time.sleep(.28)
    return c.js("""const input=[...document.querySelectorAll('.xterm-helper-textarea')].find(e=>e.offsetWidth>0);
if(!input||document.activeElement!==input)return '';
const data=new DataTransfer();
input.dispatchEvent(new ClipboardEvent('copy',{clipboardData:data,bubbles:true,cancelable:true}));
const lines=data.getData('text/plain').trimEnd().split(/\\r?\\n/);
const marker="""+json.dumps(prefix)+""";
if(marker===null){
 const last=lines.at(-1)||'';
 if(last.trim()==='>')return 'busy';
 return /cloudshell-user[^\\n]*\\$$/.test(last)?'ready':'wait';
}
return lines.reverse().find(line=>line.startsWith(marker))||'';""")


def idle(c,seconds):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:
            state=current_result(c)
        except Stop:
            state='wait'
        if state=='ready':
            return True
        if state=='busy':
            return False
        time.sleep(1)
    return False


def wait_prompt(c):
    # A restored terminal may be running a job or contain unfinished input.
    # Only use a visible idle shell. Never send Enter to recover a busy one.
    if idle(c,8):
        return
    tabs=int(c.js("return String(document.querySelectorAll('[role=dialog] .cs-header-tab').length)"))
    for i in reversed(range(min(tabs,5))):
        switched=c.js("""const tab=document.querySelectorAll('[role=dialog] .cs-header-tab')["""+str(i)+"""];
if(!tab||!/^Сессия [0-9]+$/.test(tab.innerText)||tab.closest('[aria-selected=true]'))return '';
tab.click();return 'switched'""")
        if switched=='switched':
            time.sleep(.8)
            if idle(c,5):
                return
    # Ask Cloud Shell for one isolated tab if all restored sessions are busy.
    if tabs==1 and c.js("""const b=document.querySelector('[role=dialog] button[title="Создать сессию"]');
if(!b||b.disabled)return '';b.click();return 'opened'""")=='opened':
        c.wait("return document.querySelectorAll('[role=dialog] .cs-header-tab').length===2")
        if idle(c,35):
            return
    raise Stop('Проверьте вход в препрод и наличие свободного приглашения Cloud Shell.')


def copy_result(c,prefix):
    return current_result(c,prefix)


def command(c,body,seconds=50):
    prefix='LN'+secrets.token_hex(7).upper()
    # Only emit a value with this invocation's marker after the command finishes.
    paste(c,'( r=$('+body+') && printf "'+prefix+'%s\\n" "$r" || echo '+prefix+'FAILED )')
    end=time.monotonic()+seconds
    time.sleep(2)
    while time.monotonic()<end:
        try:
            result=copy_result(c,prefix)
        except Stop:
            time.sleep(.8)
            continue
        if result:
            value=result[len(prefix):]
            check(value and value!='FAILED','Cloud Shell не подтвердил операцию. Проверьте доступ в препрод.')
            return value
        time.sleep(1.5)
    raise Stop('Cloud Shell не подтвердил результат. Проверьте сессию препрода.')

def object_status(c,name):
    check(re.fullmatch(r'linkini-[0-9a-f]{64}\.html',name),'Неверное имя объекта.')
    BUCKET,FOLDER,API=c.target.bucket,c.target.folder,c.target.api
    base=f'yc storage bucket get {BUCKET} --folder-id {FOLDER} --format json'
    listing=f'yc storage s3api list-objects --bucket {BUCKET} --prefix {name} --max-keys 2 --folder-id {FOLDER} --format json'
    folder='import json,sys;b=json.load(sys.stdin);print(b.get("folder_id",b.get("folderId")))'
    member=('import json,sys;d=json.load(sys.stdin);v=d.get("contents",[]);'
            'print("STOP" if d.get("name")!="'+BUCKET+'" or d.get("prefix")!="'+name+'" or d.get("is_truncated") else '
            '"EXISTS" if v and v[0].get("key")==d["prefix"] else "EMPTY" if not v and not d.get("key_count") else "STOP")')
    check(command(c,'test "$(yc config get endpoint)" = '+API+' && '+base+' | python3 -c '+shlex.quote(folder))==FOLDER,'У бакета другой каталог.')
    status=command(c,listing+' | python3 -c '+shlex.quote(member))
    check(status in ('EXISTS','EMPTY'),'Объект не подтверждён.')
    return status

def sign(c,name):
    check(re.fullmatch(r'linkini-[0-9a-f]{64}\.html',name),'Неверное имя объекта.')
    BUCKET,FOLDER,API=c.target.bucket,c.target.folder,c.target.api
    return command(c,'test "$(yc config get endpoint)" = '+API+' && yc storage s3 presign s3://'+BUCKET+'/'+name+' --expires-in 3600 --folder-id '+FOLDER)

def publish(c,files,check_only=False):
    STORAGE,BUCKET=c.target.storage,c.target.bucket
    item=files['index.html']
    name='linkini-'+item[3]+'.html'
    status=object_status(c,name)
    if check_only:
        return None,None,status
    if status=='EMPTY':
        c.upload(name,item[0].read_bytes())
    url=sign(c,name)
    args=SimpleNamespace(environment='preprod',storage_host=STORAGE,bucket=BUCKET,object=name,hours=1)
    result=verify_console(args,files,url)
    check(result['delivery']=='inline','Сервер предложил скачивание. Ссылка не выдана.')
    return url,result,status

def share(path, check_only=False):
    target = load_target()
    check(sys.platform == 'darwin', 'Командная публикация через Яндекс Браузер доступна на macOS.')
    with tempfile.TemporaryDirectory(prefix='linkini-') as tmp:
        files,_=snapshot(path,Path(tmp))
        check(len(files)==1,'Соберите один автономный HTML.')
        c=Console(target)
        start(c)
        wait_prompt(c)
        url,_,state=publish(c,files,check_only)
        try:
            apple(f'''tell application "Yandex"
set w to window id {c.window}
if (count of tabs of w) is 1 and (URL of active tab of w) is "{target.base}" then close w
end tell''')
        except Stop:
            pass
        return state if check_only else url


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('html',nargs='?',type=Path)
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--check',action='store_true',help='Проверить назначение и объект без загрузки и подписи')
    group.add_argument('--copy',action='store_true',help='Только скопировать ссылку, не печатать её')
    group.add_argument('--profile-check',action='store_true',help='Проверить локальные настройки без сети')
    args=parser.parse_args()
    if args.profile_check:
        load_target()
        print('OK')
        return
    result=share(args.html or source(Path.cwd()), args.check)
    if args.copy:
        check(subprocess.run(['pbcopy'],input=result.encode(),timeout=8).returncode==0,
              'Проверьте доступ к буферу обмена.')
    else:
        print(result)


if __name__=='__main__':
    try:
        main()
    except Stop as e:
        sys.exit('Linkini: '+str(e))
    except (ValueError,OSError,KeyError,AttributeError,TypeError,subprocess.TimeoutExpired):
        sys.exit('Linkini: не удалось подтвердить публикацию. Проверьте настройки и вход в консоль.')
