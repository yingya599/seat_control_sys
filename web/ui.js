'use strict';
const $ = (id) => document.getElementById(id);
let state, busy = false, alertId, signature, errorTimer, refreshing = false, signedOut = false, revision = 0;
const write = (id,text) => { $(id).textContent = text; };

async function request(path, data) {
  const r = await fetch(path, data === undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  });
  const value = await r.json();
  if (!r.ok) throw new Error(value.error || '请求失败');
  return value;
}
function error(message) {
  clearTimeout(errorTimer);
  write('error', message);
  $('error').hidden = false;
  errorTimer = setTimeout(() => { $('error').hidden = true; }, 4500);
}
function loginScreen(show) {
  $('sign-in').hidden = !show;
  $('app').hidden = $('logout').hidden = show;
  if(show) write('identity', '');
}
async function update() {
  if (busy || refreshing || signedOut) return;
  const previous = revision;
  refreshing = true;
  try {
    const snapshot = await request('/api/state');
    if (previous === revision && !busy) render(snapshot);
  } catch (e) {
    if (e.message === '请登录。') {signedOut = true; loginScreen(true);}
    else { if(!state) loginScreen(true); error('无法连接工位服务。'); }
  } finally { refreshing = false; }
}
async function act(action, extra={}) {
  if (busy) return;
  busy = true;
  revision += 1;
  $('actions').querySelectorAll('button').forEach(b => { b.disabled = true; });
  try {
    render(await request('/api/action', {action, session:state?.session, ...extra}));
    if (action === 'checkin') $('code').reset();
  } catch(e) { error(e.message); }
  finally {
    busy = false;
    $('actions').querySelectorAll('button').forEach(b => { b.disabled = false; });
  }
}
function render(s) {
  state = s;
  loginScreen(false);
  const me = s.user, admin = me === 'admin', mine = s.owner === me;
  const first = s.queue[0] === me, waiting = s.queue.includes(me);
  $('admin').hidden = !admin;
  write('identity', admin ? '管理员' : '用户 ' + me);
  write('mode', s.mode === 'demo' ? '桌面演示' : '实物联调');
  write('phase', s.label);
  write('lux', s.lux === null || !s.sensor ? '—' : s.lux.toFixed(1));
  write('lamp', s.lamp === null ? '未知' : s.mode === 'hardware' && !s.feedback ? (s.lamp ? '输出开' : '输出关') : s.lamp ? '已开' : '已关');
  write('sensor', s.sensor ? '照度在线' : '等待有效照度');
  write('device', s.device ? '终端在线' : '终端离线');
  write('env', s.env ? `工位环境 ${s.env[0]} °C · ${s.env[1]}% RH` : '');
  write('queue', s.queue.length ? s.queue.join(' → ') : '暂无候补');
  write('hint', s.phase === 'fault' ? '等待确认关灯和终端状态，暂停交接。'
    : mine ? (s.hold ? '等待可靠的照度读数，空闲计时已暂停。' : '可以控制本工位台灯。离开时请签退。')
    : first && s.phase === 'invited' ? '轮到你了。到工位后请求显示签到码。'
    : first && s.phase === 'code' ? '请查看工位实体屏幕。'
    : s.owner ? '当前使用者 ' + s.owner : '到场签到后可以控制台灯。');
  $('countdown').hidden = s.remaining === null;
  write('countdown', s.remaining === null ? '' : `${s.hold ? '暂停 · ' : ''}剩余 ${s.remaining} 秒`);
  if (s.alert?.id !== alertId) {
    alertId = s.alert?.id;
    $('notice').hidden = !s.alert;
    write('notice', s.alert?.text || '');
  }
  const commands = [];
  if (!admin) {
    if (mine) {
      commands.push([s.lamp ? '关闭台灯' : '开启台灯','lamp',{on:!s.lamp}]);
      if (s.canExtend) commands.push(['继续使用一次','extend',{}]);
      commands.push(['结束使用','end',{},true]);
    } else if (waiting) {
      if (first && s.phase === 'invited') commands.push(['到场签到','arrive',{}]);
      commands.push(['退出候补','cancel',{},true]);
    } else commands.push([s.phase === 'free' ? '申请工位' : '加入候补','join',{}]);
  }
  const next = JSON.stringify(commands);
  if(signature !== next) {
    signature = next;
    $('actions').replaceChildren(...commands.map(([label,key,args,secondary]) => {
      const b = document.createElement('button');
      b.textContent = label;
      if (secondary) b.className = 'secondary';
      b.addEventListener('click', () => act(key,args));
      return b;
    }));
  }
  $('code').hidden = !(s.phase === 'code' && first);
  if(admin) {
    write('screen', s.demoCode ? '模拟实体屏 · 签到码 ' + s.demoCode : '终端 ' + (s.screen || '待确认'));
    $('mock').hidden = !s.mock;
    $('events').replaceChildren(...s.events.map(([ts, text]) => {
      const li = document.createElement('li');
      li.textContent = new Date(ts * 1000).toLocaleTimeString('zh-CN',{hour12:false}) + '  ' + text;
      return li;
    }));
  }
  chart(s.history);
}
function chart(values) {
  const canvas = $('trend'), ctx = canvas.getContext('2d'), w=canvas.width,h=canvas.height;
  ctx.clearRect(0,0,w,h);
  ctx.strokeStyle='#d9e3d7';ctx.lineWidth=1;
  for(const y of [18,48,78]) {ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(w,y);ctx.stroke();}
  if(values.length<2) return;
  const max=Math.max(1,...values)*1.12;
  ctx.beginPath(); ctx.strokeStyle='#247d65';ctx.lineWidth=3;
  values.forEach((v,i) => {const x=i*w/(values.length-1), y=h-6-v/max*(h-12); if(i)ctx.lineTo(x,y);else ctx.moveTo(x,y);});
  ctx.stroke();
}
$('code').addEventListener('submit', e => { e.preventDefault(); act('checkin',{code:new FormData(e.target).get('code')}); });
$('login').addEventListener('submit', async e => {
  e.preventDefault();
  try {await request('/api/login',Object.fromEntries(new FormData(e.target))); e.target.reset(); signedOut=false; await update();}
  catch(e){error(e.message);}
});
$('logout').addEventListener('click',async()=>{try{await request('/api/logout',{});state=null;alertId=null;signedOut=true;$('notice').hidden=true;loginScreen(true);}catch(e){error(e.message);}});
$('sim').addEventListener('click',async e=>{if(e.target.dataset.light) try{await request('/api/demo',{light:e.target.dataset.light});await update();}catch(e){error(e.message);}});
setInterval(update,700);
update();
