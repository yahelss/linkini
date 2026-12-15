"""Use the visible Object Storage console in Yandex Browser on macOS."""
import base64
import json
import re
import subprocess
import time
from linkini import Stop, check

def apple(script):
    proc=subprocess.run(['osascript','-'],input=script.encode(),capture_output=True,timeout=80)
    if proc.returncode:
        raise Stop('Яндекс Браузер не выполнил AppleScript. Проверьте разрешения macOS для управления Яндекс Браузером и JavaScript из Apple Events.')
    return proc.stdout.decode().strip()

class Console:
    def __init__(self, target):
        self.target=target
        base=target.base
        self.base=base
        self.window=int(apple(f'''tell application "Yandex"
set w to make new window
set URL of active tab of w to "{base}/settings"
return id of w
end tell'''))

    def js(self, body):
        script='(()=>{if(!['+json.dumps(self.base)+','+json.dumps(self.base+"/settings")+','+json.dumps(self.base+"/security")+'].includes(location.origin+location.pathname))return "OUT";'+body+'})()'
        out=apple(f'''tell application "Yandex"
set t to active tab of window id {self.window}
if URL of t does not start with "{self.base}" then return "OUT"
return execute t javascript {json.dumps(script,ensure_ascii=False)}
end tell''')
        check(out!='OUT','Страница изменилась. Проверка остановлена.')
        return out

    def wait(self,body,seconds=75):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            value=self.js(body)
            if value and value not in ('false','undefined','null','missing value'):
                return value
            time.sleep(.65)
        raise Stop('Проверьте доступ к бакету и Cloud Shell в русской консоли препрода. Загрузка не подтверждена.')

    def select(self,name,data):
        encoded=base64.b64encode(data).decode()
        result=self.js('''const e=document.querySelector('input[type=file][data-qa=qa-file-input]');
if(!e || location.origin+location.pathname!=='''+json.dumps(self.base)+''')return 'stop';
const raw=atob('''+json.dumps(encoded)+''');
const t=new DataTransfer();
t.items.add(new File([Uint8Array.from(raw,c=>c.charCodeAt(0))],'''+json.dumps(name)+''',{type:'text/html'}));
e.files=t.files;e.dispatchEvent(new Event('change',{bubbles:true}));return 'selected' ''')
        check(result=='selected','Файл не выбран. Проверьте адрес бакета.')

    def goto(self,suffix):
        apple(f'''tell application "Yandex"
set t to active tab of window id {self.window}
if URL of t starts with "{self.base}" then set URL of t to "{self.base}{suffix}"
end tell''')

    def confirm_private(self):
        for attempt in range(2):
            try:
                self.wait("""return location.pathname.endsWith('/settings') &&
                    (!!document.querySelector('input[value=private]') ||
                     document.body.innerText.includes('нет доступа'))""",45)
                break
            except Stop:
                if attempt:
                    raise Stop('Не удалось открыть настройки бакета. Проверьте вход в препрод и доступ к бакету.')
                self.goto('/settings')
        self.wait("""return document.querySelectorAll('input:checked[value=private]').length===3 &&
            !!document.querySelector('input:checked[value=STANDARD]')""",8)
        self.goto('/security?tab=policy')
        self.wait("""return location.search.includes('tab=policy') && document.body.innerText.includes('Настройте политику доступа для бакета')""")
        self.goto('')
        self.wait("""return location.origin+location.pathname==="""+json.dumps(self.base)+"""&& !!document.querySelector('input[type=file][data-qa=qa-file-input]')""")

    def upload(self,name,data):
        self.select(name,data)
        self.wait("""return [...document.querySelectorAll('[role=dialog]')].some(d=>d.innerText.includes('Загрузка объектов')&&d.innerText.includes("""+json.dumps(name)+"""))""")
        out=self.js("""const d=[...document.querySelectorAll('[role=dialog]')].find(d=>d.innerText.includes('Загрузка объектов')),b=d?.querySelector('button[data-qa=submit-button]');
if(d&&location.origin+location.pathname==="""+json.dumps(self.base)+""" && d.innerText.includes("""+json.dumps(name)+""") && d.innerText.includes('Стандартное') && d.innerText.split('Стандартное').length===2 && b?.innerText==='Загрузить'&&!b.disabled){b.click();return 'submitted'}return 'stop'""")
        check(out=='submitted','Не подтверждены имя, класс или количество файлов. Проверьте форму.')
        self.wait("""return document.body.innerText.includes('Загрузка завершена')||[...document.links].some(a=>a.innerText==="""+json.dumps(name)+""")""",90)
