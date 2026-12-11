import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
const work = await mkdtemp(join(tmpdir(), 'servicemate-browser-'));
const app = 'http://127.0.0.1:8767/';
const server = spawn('python', ['-B','-m','servicemate.web','--offline','--port','8767','--db',join(work,'demo.sqlite'),'--log',join(work,'demo.jsonl')], {windowsHide:true});
const edge = spawn('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', [
  '--headless=new','--disable-gpu','--no-first-run','--disable-background-networking',
  '--remote-debugging-port=8768','--window-size=1250,900',
  '--user-data-dir='+join(work,'edge'),app], {windowsHide:true,stdio:'ignore'});
const wait = ms => new Promise(r=>setTimeout(r,ms));
async function until(fn) {
  for (let i=0;i<100;i++) {
    try { const value=await fn(); if(value) return value; } catch {}
    await wait(150);
  }
  throw new Error('Browser evidence action timed out');
}
let socket;
try {
  const page=await until(async()=> (await (await fetch('http://127.0.0.1:8768/json/list')).json()).find(p=>p.type==='page'));
  socket=new WebSocket(page.webSocketDebuggerUrl);
  await once(socket,'open');
  let id=0;
  const pending=new Map();
  socket.addEventListener('message', e=>{
    const response=JSON.parse(e.data);
    const handler=pending.get(response.id);
    if(handler){pending.delete(response.id); handler(response);}
  });
  const cdp=(method,params={})=>new Promise((resolve,reject)=>{
    const request=++id;
    pending.set(request,p=>p.error?reject(p.error):resolve(p.result));
    socket.send(JSON.stringify({id:request,method,params}));
  });
  const js=async expression=>{
    const result=await cdp('Runtime.evaluate',{expression,returnByValue:true});
    if(result.exceptionDetails) throw new Error('Application evaluation error');
    return result.result.value;
  };
  const screenshot=async filename=>{
    const data=await cdp('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
    await writeFile(join('artifacts',filename),Buffer.from(data.data,'base64'));
  };
  const visible=text=>until(()=>js(`document.querySelector('#messages').innerText.includes(${JSON.stringify(text)}) && !document.querySelector('#send').disabled`));
  const send=text=>js(`document.querySelector('#message').value=${JSON.stringify(text)};document.querySelector('#send').click();true`);
  await cdp('Page.navigate',{url:app});
  await visible('Welcome!');
  await send('Book Hall on 2026-12-22 at 10:00');
  await visible('Would you like me to book it?');
  await screenshot('local-confirmation.png');
  await send('yes');
  await visible('Booking confirmed');
  await screenshot('local-booking.png');
  await js("document.querySelector('#new').click();true");
  await visible('Welcome!');
  await send('What do you remember about me?');
  await visible('Booked Hall');
  await screenshot('local-memory.png');
  const events=await readFile(join(work,'demo.jsonl'));
  await writeFile(join('artifacts','local-browser-events.jsonl'),events);
  console.log('Captured confirmation, booking, and memory in a new browser session.');
} finally {
  socket?.close(); edge.kill(); server.kill();
}
