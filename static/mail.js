// The floating mail window. Uses $, el, icon, api, when, me and phone from app.js.
// Checking for new mail uses no AI. Summaries are asked for only while the window is open.
const EVERY=60000;
let box=null,known=null,fresh=new Set(),tried=new Set(),working=false,problem='',offline=false,polling=false,round=0,openId=null,audio=null,reply=null;
let done={}; // what this page already knows about each email, so a list answered a moment earlier cannot undo it
let sound=true;try{sound=localStorage.getItem('mailsound')!=='off'}catch{}

// ---- sound ----
// Browsers allow sound only after the first click or key press on the page.
const wake=()=>{try{audio=audio||new AudioContext();audio.resume()}catch{}};
['pointerdown','keydown'].forEach(e=>addEventListener(e,wake,{passive:true}));
function ding(){
  if(!sound||!audio||audio.state!=='running')return;
  [[880,0],[1174.7,.16]].forEach(([f,at])=>{
    const o=audio.createOscillator(),g=audio.createGain(),t=audio.currentTime+at;
    o.type='sine';o.frequency.value=f;g.gain.setValueAtTime(.0001,t);g.gain.exponentialRampToValueAtTime(.22,t+.02);g.gain.exponentialRampToValueAtTime(.0001,t+.5);
    o.connect(g).connect(audio.destination);o.start(t);o.stop(t+.55)});
}

// ---- new mail ----
async function poll(){
  if(polling||!me||!me.modules.length)return;
  polling=true;const mine=round;
  try{
    const r=await api('/api/inbox');if(mine!==round)return;
    offline=false;problem='';box=r;r.mails.forEach(m=>{const d=done[m.id]||{};m.note=m.note||d.note||null;m.replied=m.replied||!!d.replied;m.opened=m.opened||!!d.opened});
    const ids=r.mails.map(m=>m.id),added=known?ids.filter(i=>!known.has(i)):[];
    known=new Set([...(known||[]),...ids]);
    if(added.length){added.forEach(i=>fresh.add(i));ding()}
    draw();if(!$('mails').hidden)summarise();
  }catch(e){
    if(mine!==round)return;
    // TypeError means the app itself did not answer. The list is updated as soon as it is back.
    offline=e instanceof TypeError;problem=offline?'The agent is offline. The list will update when it is back.':e.message;draw();
  }finally{polling=false;if(mine!==round)poll()}
}
function mailReset(){  // another login, or another mailbox
  round++;box=null;done={};known=null;fresh.clear();tried.clear();problem='';closeMail();
  const off=!me||!me.modules.length;$('fab').hidden=off;if(off)mailOpen(false);draw();poll();
}
setInterval(poll,EVERY);addEventListener('online',poll);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll()});

async function summarise(ids){
  if(working||!box||!box.connected)return;
  const first=box.mails.slice(0,box.batch).map(m=>m.id);  // by itself only the newest ones; older ones when asked, to save AI requests
  const need=(ids||first).filter(i=>{const m=box.mails.find(x=>x.id===i);return m&&!m.note&&(ids||!tried.has(i))}).slice(0,box.batch);
  if(!need.length)return;
  working=true;const mine=round;need.forEach(i=>tried.add(i));draw();
  try{const notes=await api('/api/inbox/summaries',{ids:need});if(mine===round){problem='';for(const i in notes)done[i]={...done[i],note:notes[i]};box.mails.forEach(m=>{if(notes[m.id])m.note=notes[m.id]})}}
  catch(e){if(mine===round)problem=e instanceof TypeError?'The agent is offline. The list will update when it is back.':e.message}
  working=false;if(mine!==round)return;
  draw();fillSummary();
  if(!$('mails').hidden&&!problem)summarise();  // an email that arrived meanwhile
}

// ---- the list ----
function draw(){
  const list=box&&box.mails||[],n=list.filter(m=>!m.opened).length;
  $('fabn').textContent=n>=20&&box.more?n+'+':n;$('fabn').hidden=!n;$('fab').classList.toggle('new',!!fresh.size&&$('mails').hidden);
  $('fab').setAttribute('aria-label','Unread emails: '+n+(fresh.size?', '+fresh.size+' new':''));
  $('mailsub').textContent=box&&box.connected?box.account:'';
  $('mailmsg').textContent=problem;$('mailmsg').hidden=!problem;
  if($('mails').hidden)return;
  const rows=list.map(m=>{
    const b=el('button','mrow'+(m.opened?' seen':'')),top=el('div','mtop');
    top.append(el('b','',m.name),el('small','',when(m.received)));b.append(top,el('span','msubj',m.subject));
    b.append(m.note?el('span','msum',m.note.short):el('span','msum wait',working&&tried.has(m.id)?'Summarising...':'No summary yet'));
    const tags=[fresh.has(m.id)&&['New','accent'],m.urgent&&['Urgent','bad'],m.note&&m.note.suspicious&&['Suspicious','warn'],m.note&&m.note.todo&&['Action needed','blue'],m.replied&&['Replied','mute']].filter(Boolean);
    if(tags.length){const t=el('div','mtags');tags.forEach(([x,c])=>{const s=el('span','tag',x);s.style.setProperty('--c','var(--'+c+')');t.append(s)});b.append(t)}
    b.onclick=()=>openMail(m.id);return b});
  const foot=[];
  if(box&&box.connected){
    const rest=list.filter(m=>!m.note);
    if(rest.length&&!working){const b=el('button','ghost','Summarise '+Math.min(rest.length,box.batch)+' more');b.onclick=()=>summarise(rest.slice(0,box.batch).map(m=>m.id));foot.push(b)}
    const say=[box.hidden?box.hidden+(box.hidden===1?' promotion is':' promotions are')+' hidden':'',box.more?'only the newest '+list.length+' are shown':''].filter(Boolean).join(', ');
    if(say)foot.push(el('p','mute',say[0].toUpperCase()+say.slice(1)+'.'));
  }
  const none=!box?(problem?'':'Checking your mail...'):!box.connected?'Connect Outlook or Gmail first, on the Connections page.':'No unread emails from the last '+box.days+' days.';
  const at=$('maillist').scrollTop;$('maillist').replaceChildren(...(rows.length?rows:none?[el('p','mute none',none)]:[]),...foot);$('maillist').scrollTop=at;
}
function mailOpen(on){
  $('mails').hidden=!on;$('fab').setAttribute('aria-expanded',on);
  if(on){draw();poll();summarise()}else{fresh.clear();draw()}
}
function soundLook(){const b=$('mailsound');b.replaceChildren(icon(sound?'bell':'belloff'));b.title=sound?'Sound is on':'Sound is off';b.setAttribute('aria-label',b.title);b.setAttribute('aria-pressed',sound)}
$('fab').onclick=()=>mailOpen($('mails').hidden);
$('mailx').onclick=()=>{mailOpen(false);$('fab').focus()};
$('mailnow').onclick=()=>{tried.clear();problem='';poll();summarise()};
$('mailsound').onclick=()=>{sound=!sound;try{localStorage.setItem('mailsound',sound?'on':'off')}catch{}soundLook();wake();setTimeout(ding,60)};
soundLook();
addEventListener('keydown',e=>{if(e.key==='Escape'&&!$('mails').hidden)openId?goBack():mailOpen(false)});

// ---- one email, in the same window made larger ----
let current=null;
function openMail(id){
  const m=box.mails.find(x=>x.id===id);if(!m)return;
  current=m;openId=id;reply=null;fresh.delete(id);
  if(!m.opened){m.opened=true;done[id]={...done[id],opened:true};api('/api/inbox/opened',{id}).catch(()=>{});draw()}
  $('mvsubject').textContent=m.subject;$('mvfrom').textContent=(m.address&&m.address!==m.name?m.name+' <'+m.address+'>':m.name)+'  ·  '+when(m.received);
  $('mvoriginal').hidden=$('mvreply').hidden=true;$('mvoriginal').replaceChildren();$('mvreply').replaceChildren();$('mverr').textContent='';
  $('mvopen').disabled=$('mvgen').disabled=false;$('mvopen').lastChild.textContent='Open original mail';$('mvgen').lastChild.textContent='Generate a response';
  fillSummary();$('mailview').hidden=false;$('mails').classList.add('wide');$('mvbody').scrollTop=0;$('mvback').focus();
  if(!m.note)summarise([id]).then(fillSummary);
}
function closeMail(){openId=null;current=null;reply=null;$('mailview').hidden=true;$('mails').classList.remove('wide')}
function goBack(){
  if(reply&&reply.edited()&&!confirm('Leave this email? Your changes to the reply will be lost.'))return;
  closeMail();draw();$('mailx').focus();poll();
}
function fillSummary(){
  if(!openId)return;
  const m=(box&&box.mails.find(x=>x.id===openId))||current,c=$('mvsummary');if(m.note)current=m;
  c.replaceChildren(el('b','','Summary'));
  if(!m.note){c.append(el('p','mute',working?'Summarising...':problem||'No summary yet.'));return}
  if(m.note.suspicious)c.append(el('p','warn','Be careful: this email looks suspicious. Check the sender before you answer or open anything.'));
  c.append(el('p','mvtext',m.note.full));
  if(m.note.todo){c.append(el('b','','What you need to do'),el('p','mvtext',m.note.todo))}
}
// Runs one button's work. An answer that comes after another email was opened is ignored.
async function mvRun(button,text,work){
  const id=openId,old=button.lastChild.textContent;button.disabled=true;button.lastChild.textContent=text;$('mverr').textContent='';
  try{const r=await work();if(id===openId)return r}
  catch(e){if(id===openId)$('mverr').textContent=e instanceof TypeError?'Could not reach the app. Check that it is running, then try again.':e.message}
  finally{if(id===openId){button.disabled=false;button.lastChild.textContent=old}}
}
$('mvback').onclick=goBack;
$('mvx').onclick=()=>{mailOpen(false);$('fab').focus()};  // only hides it, so an unfinished reply is still there afterwards
$('mvopen').onclick=async()=>{
  const c=$('mvoriginal');
  if(c.childElementCount){c.hidden=!c.hidden;$('mvopen').lastChild.textContent=c.hidden?'Open original mail':'Hide original mail';if(!c.hidden)c.scrollIntoView({block:'nearest'});return}
  const o=await mvRun($('mvopen'),'Opening...',()=>api('/api/inbox/original',{id:openId}));if(!o)return;
  c.append(el('b','','Original mail'));
  if(o.files.length)c.append(el('p','mute','Attachments: '+o.files.join(', ')));
  c.append(el('p','mvtext',o.text));
  if(o.link){const a=el('a','ghost','Open in '+box.label);a.href=o.link;a.target='_blank';a.rel='noopener noreferrer';const r=el('div','row');r.append(a);c.append(r)}
  c.hidden=false;$('mvopen').lastChild.textContent='Hide original mail';c.scrollIntoView({block:'nearest'});
};
$('mvgen').onclick=async()=>{
  if(reply&&reply.edited()&&!confirm('Replace your edited reply with a new one?'))return;
  const d=await mvRun($('mvgen'),'Writing...',()=>api('/api/inbox/reply',{id:openId}));if(!d)return;
  $('mvgen').lastChild.textContent='Generate again';showReply(d);refresh();
};
function showReply(d){
  const c=$('mvreply'),t=el('textarea'),r=el('div','row'),dl=el('dl'),row=(k,v,w)=>dl.append(el('dt','',k),el('dd',w||'',v));
  const send=el('button','solid'),edit=el('button','ghost','Edit'),drop=el('button','ghost','Discard');send.append(icon('send'),el('span','','Send'));
  row('From',d.args.from);row('To',d.args.to.join(', '));
  if((d.args.outside||[]).length)row('Check','This address is outside your company. Make sure it is right.','warn');
  row('Subject',d.args.subject);
  t.value=d.args.body;t.readOnly=true;t.setAttribute('aria-label','Reply');
  const fit=()=>{t.style.height='auto';t.style.height=t.scrollHeight+4+'px'};t.oninput=fit;
  reply={edited:()=>t.value!==d.args.body};
  edit.onclick=()=>{t.readOnly=!t.readOnly;edit.textContent=t.readOnly?'Edit':'Done editing';if(!t.readOnly)t.focus()};
  const end=(text,kind)=>{reply=null;t.readOnly=true;r.replaceChildren(el('span','tag',text));r.firstChild.style.setProperty('--c','var(--'+kind+')');refresh()};
  send.onclick=async()=>{
    const m=current;edit.disabled=drop.disabled=$('mvgen').disabled=true;t.readOnly=true;edit.textContent='Edit';
    const x=await mvRun(send,'Sending...',()=>api('/api/inbox/send',{action:d.id,body:t.value}));
    $('mvgen').disabled=false;edit.disabled=drop.disabled=false;
    if(x){if(m){m.replied=true;done[m.id]={...done[m.id],replied:true}}c.firstChild.textContent='Your reply';end(x.status==='simulated'?x.message:'Reply sent.','accent')}
    refresh()};
  drop.onclick=async()=>{const x=await mvRun(drop,'Discard',()=>api('/api/actions/'+d.id+'/cancel',{}));if(x){c.hidden=true;c.replaceChildren();reply=null;$('mvgen').lastChild.textContent='Generate a response';refresh()}};
  drop.replaceChildren(el('span','','Discard'));
  r.append(send,edit,drop);c.replaceChildren(el('b','','Reply, not sent yet'),dl,t,r);c.hidden=false;fit();c.scrollIntoView({block:'nearest'});
}
if(me)mailReset(); // the page may have started before this file was loaded
