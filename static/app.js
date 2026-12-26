const $=id=>document.getElementById(id);
// Text is always set as text, never as HTML, so data cannot run code on this page.
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e};
const icon=n=>{const s=document.createElementNS('http://www.w3.org/2000/svg','svg'),u=document.createElementNS(s.namespaceURI,'use');s.setAttribute('class','ic');u.setAttribute('href','#i-'+n);s.append(u);return s};
const num=x=>x.toLocaleString('en-IN');
const when=t=>new Date(t).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'numeric',month:'short',hour:'numeric',minute:'2-digit'});
async function api(url,body){
  const r=await fetch(url,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw Object.assign(Error(typeof d.detail==='string'?d.detail:'Something went wrong'),{usage:d.usage});
  return d;
}
let me=null,chat='',earlier=0,busy=false,opening=0,toEnd=false,data={drafts:[],decided:[],reports:[],activity:[],sent_today:0,tokens_today:0};

// ---- theme ----
const dark=matchMedia('(prefers-color-scheme:dark)');
function theme(set){
  try{if(set==='system')localStorage.removeItem('theme');else if(set)localStorage.setItem('theme',set)}catch{}
  let saved=set;if(!saved)try{saved=localStorage.getItem('theme')}catch{}
  saved=saved||'system';
  document.documentElement.dataset.look=saved==='system'?(dark.matches?'dark':'light'):saved;
  document.querySelectorAll('[data-theme-set]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.themeSet===saved));
}
theme();dark.addEventListener('change',()=>theme());
document.querySelectorAll('[data-theme-set]').forEach(b=>b.onclick=()=>theme(b.dataset.themeSet));

// ---- sections ----
const PAGES={home:['Home','Your day at a glance'],chat:['Chat','Ask in plain words. Nothing is sent until you confirm.'],drafts:['Approvals','Emails and meetings to decide, and what you decided before'],
  reports:['Reports','Excel and PDF files made for you'],activity:['Activity','What the assistant did for this login'],connections:['Connections','Each admin connects their own accounts']};
let tab='home';
function show(name){
  tab=name;document.body.dataset.page=name;if(phone())listOpen(false);[$('title').textContent,$('sub').textContent]=PAGES[name];
  for(const k in PAGES)$('view-'+k).hidden=k!==name;
  document.querySelectorAll('[data-tab]').forEach(b=>b.dataset.tab===name?b.setAttribute('aria-current','page'):b.removeAttribute('aria-current'));
  $('fresh').hidden=name!=='chat'||!$('msgs').childElementCount;
  $('f').hidden=name!=='home'&&name!=='chat';
  if(name!=='chat')refresh();else if(toEnd){toEnd=false;$('log').scrollTop=$('log').scrollHeight}
}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{
  // Chat opens its history. A second click closes it. On a phone the list covers the page, so only the second tap opens it.
  const was=tab,name=b.dataset.tab;show(name);if(name==='chat'&&(was==='chat'||!phone()))listOpen(was!=='chat'||$('history').hidden)});
document.querySelectorAll('[data-go]').forEach(b=>b.onclick=()=>show(b.dataset.go));

async function refresh(){
  if(!me||!me.modules.length)return;
  try{data=await api('/api/overview')}catch{return}
  $('s-drafts').textContent=num(data.drafts.length);$('s-sent').textContent=num(data.sent_today);$('s-tokens').textContent=num(data.tokens_today);
  $('badge').textContent=data.drafts.length;$('badge').hidden=!data.drafts.length;
  if(tab==='drafts'){
    const none='Nothing to approve now. New emails and meetings appear here for you to confirm or cancel.';
    fill('drafts',[...(data.drafts.length?data.drafts.map(action):[el('div','card empty-note',none)]),
      ...(data.decided.length?[el('h3','part','History'),...data.decided.map(action)]:[])],none);data.decided.forEach(settled)}
  if(tab==='reports')fill('reports',data.reports.map(file),'No reports yet. Ask for an Excel or a PDF in Chat.');
  if(tab==='activity'){const c=el('div','card');// The "Draft prepared" line already covers these, and "used send email" would sound like it was sent.
    const list=data.activity.filter(a=>!(a.event==='tool'&&['send_email','create_event'].includes(a.detail.tool)));c.append(...list.map(event));fill('activity',data.activity.length?[c]:[],'Nothing yet.')}
}
const fill=(name,items,none)=>$('view-'+name).replaceChildren(...(items.length?items:[el('div','card empty-note',none)]));

function mailboxEvent(e){
  const m=/^(outlook|gmail)_(.+)$/.exec(e),name=m&&(m[1]==='gmail'?'Gmail':'Outlook');
  return m&&{connected:[name+' connected','accent'],disconnected:[name+' disconnected','mute'],connect_failed:[name+' sign-in failed','bad'],app_saved:[name+' keys saved','accent'],app_removed:[name+' keys removed','mute'],app_viewed:[name+' secret viewed','mute']}[m[2]];
}
function event(a){
  const d=a.detail,to=x=>(x.to||x.attendees||[]).join(', ');
  const [text,color]={question:['You asked: '+d.text,'accent'],tool:['Used '+(d.tool||'').replaceAll('_',' '),'blue'],
    tool_refused:['Refused '+(d.tool||'').replaceAll('_',' ')+': '+d.error,'bad'],action_prepared:['Draft prepared for '+to(d.args||{}),'warn'],
    action_done:['Confirmed. '+((d.result||{}).message||''),'accent'],action_failed:['Sending failed','bad'],action_cancelled:['Draft cancelled','mute'],
    tokens:['Tokens used: '+num((d.input||0)+(d.output||0)),'mute'],    chat_deleted:['Chat deleted','mute'],}[a.event]||mailboxEvent(a.event)||[a.event.replaceAll('_',' '),'mute'];
  const r=el('div','event'),dot=el('i');dot.style.setProperty('--c','var(--'+color+')');r.append(dot,el('div','',text),el('span','mute',when(a.at)));return r;
}

// ---- account and apps ----
const ABOUT={outlook:'Outlook mail and calendar',gmail:'Gmail and Google Calendar'};
// Super admin only: the Microsoft or Google Client ID and secret.
const DOTS='\u2022'.repeat(24); // stands for a saved secret that has not been fetched
const APP={outlook:{who:'Microsoft',where:'In Microsoft Entra, open the app, then Authentication, and add this as a Web redirect URI: ',id:'Application (client) ID, from the Overview page',key:'Paste the secret Value, not the Secret ID'},
 gmail:{who:'Google',where:'In Google, add this under "Authorised redirect URIs": ',id:'ends with .apps.googleusercontent.com',key:'Paste the client secret'}};
function keysForm(p,label,close){
  const g=me.apps[p],a=APP[p];
  const f=el('form','setup'),st=el('p','mute warn');
  // A hidden box with an eye and a Copy button. value() gives the real text; the secret is fetched only on a click.
  const field=(label,value,hint,load)=>{
    const l=el('label','',label),i=el('input'),line=el('div','keyline'),eye=el('button','ghost'),cp=el('button','ghost','Copy');
    i.type='password';i.value=load?DOTS:value;i.placeholder=hint;i.required=true;i.autocomplete='new-password';i.spellcheck=false;i.setAttribute('aria-label',label);
    const real=async()=>{if(i.value===DOTS)i.value=await load();return i.value};
    const look=()=>{const hidden=i.type==='password';eye.replaceChildren(icon(hidden?'eye':'eyeoff'));eye.title=(hidden?'Show ':'Hide ')+label;eye.setAttribute('aria-label',eye.title)};
    const guard=fn=>async()=>{try{await fn()}catch(e){st.textContent=e.message}};
    eye.type=cp.type='button';cp.setAttribute('aria-label','Copy '+label);
    eye.onclick=guard(async()=>{if(i.type==='password')await real();i.type=i.type==='password'?'text':'password';look()});
    cp.onclick=guard(async()=>{const v=await real();if(!v)return;
      try{await navigator.clipboard.writeText(v);cp.textContent='Copied'}catch{i.type='text';look();i.select();cp.textContent='Press Ctrl+C'}
      setTimeout(()=>cp.textContent='Copy',2000)});
    i.onfocus=()=>{if(i.value===DOTS)i.select()};
    look();line.append(i,eye,cp);l.append(line);f.append(l);return i};
  const uri=el('p','mute',a.where),code=el('code','',g.redirect),copy=el('button','ghost','Copy');copy.type='button';
  copy.onclick=async()=>{try{await navigator.clipboard.writeText(g.redirect);copy.textContent='Copied'}catch{copy.textContent='Select it and copy'}};
  uri.append(code,' ',copy);f.append(uri);
  const id=field('Client ID',g.client_id,a.id),key=field('Client secret','',a.key,g.has_secret&&(async()=>(await api('/api/setup/'+p+'/secret',{})).client_secret));
  const save=el('button','solid','Save'),no=el('button','ghost','Close'),r=el('div','row');no.type='button';no.onclick=close;r.append(save,no);
  const run=async(url,body)=>{f.querySelectorAll('button').forEach(b=>b.disabled=true);st.textContent='Checking...';
    try{await api(url,body);await load()}catch(e){st.textContent=e.message;f.querySelectorAll('button').forEach(b=>b.disabled=false)}};
  if(g.saved){const x=el('button','ghost','Remove keys');x.type='button';x.onclick=()=>{if(confirm('Remove the '+a.who+' keys saved here? Every '+label+' connected with them may be disconnected.'))run('/api/setup/'+p+'/remove',{})};r.append(x)}
  f.onsubmit=e=>{e.preventDefault();run('/api/setup/'+p,{client_id:id.value,client_secret:key.value===DOTS?'':key.value})};
  f.append(r,el('p','mute',a.who+' checks both when you save. They are stored encrypted, for all admins of this app. Changing the Client ID disconnects every '+label+'.'),st);return f;
}
function connectionCards(){
  const cards=Object.entries(me.connections).map(([p,m])=>{
    const c=el('div','card mailbox'),text=el('div'),b=el('button',m.account?'ghost':'solid',m.account?'Disconnect':'Connect '+m.label),st=el('p','mute');
    text.append(el('b','',m.label),el('p','mute',m.account?'Connected: '+m.account:ABOUT[p]+'. Read, send and book from your own account.'));
    const unset=!m.live&&!m.account&&!me.hrms;
    if(unset)text.append(el('p','mute warn',me.apps?'Not set up yet.':'Not set up yet. Ask a super admin to add the keys.'));else if(!m.live)text.append(el('p','mute warn','Simulated mailbox. No real email is sent.'));
    const other=Object.values(me.connections).find(x=>x!==m&&x.account);
    if(!unset&&!m.account&&other)text.append(el('p','mute','One mailbox at a time: connecting '+m.label+' will disconnect '+other.label+'.'));
    text.append(st);
    b.onclick=async()=>{b.disabled=true;st.textContent='';
      try{const x=await api('/api/'+(m.account?'disconnect/':'connect/')+p,{});if(x.redirect)location=x.redirect;else await load()}
      catch(e){st.textContent=e.message;b.disabled=false}};
    c.append(icon('mail'),text);
    if(me.apps){
      const s=el('button','ghost',m.live?APP[p].who+' keys':'Set up '+m.label),toggle=()=>{const f=c.querySelector('form');if(f)f.remove();else{c.append(keysForm(p,m.label,toggle));c.querySelector('input').focus()}s.setAttribute('aria-expanded',!f)};
      s.setAttribute('aria-expanded',false);s.onclick=toggle;c.append(s)}
    if(!unset)c.append(b);return c});
  const t=el('div','card mailbox'),d=el('div');d.append(el('b','','Teams and Slack'),el('p','mute','Planned. Not part of this POC.'));t.append(icon('plug'),d);
  $('view-connections').replaceChildren(...cards,t);
}
function livePill(off){
  const on=Object.values(me.connections).filter(m=>m.account),sim=on.some(m=>!m.live);
  $('live').textContent=off?'No access':!on.length?'No mailbox connected':on.map(m=>m.label+(m.live?'':' (simulated)')).join(' + ')+(sim?'':' connected');
  $('live').className='live'+(off||!on.length||sim?' off':'');
}
async function load(){
  try{me=await api('/api/me')}catch{me=null}
  const off=!me||!me.modules.length;if(me)quick();$('q').disabled=$('go').disabled=off;$('empty').querySelectorAll('button').forEach(b=>b.disabled=off);
  if(!me)return;
  $('who').value=me.id;$('greet').textContent='Hello, '+me.name;
  $('scope').textContent=off?'This role has no access to the assistant.':(me.hrms?'Can see '+me.modules.join(', ')+(me.department?' ('+me.department+' only)':'')+'. ':'')+(me.ai?'AI: '+me.ai:'No AI key: keyword mode.');
  livePill(off);$('hist').hidden=off;if(off)listOpen(false);
  if(off){for(const k of ['drafts','reports','activity','connections'])fill(k,[],'This role has no access to the assistant.');['s-drafts','s-sent','s-tokens'].forEach(i=>$(i).textContent='-');$('badge').hidden=true;$('chats').replaceChildren();window.mailReset?.();return}
  connectionCards();refresh();window.mailReset?.();await loadChats();
}

// ---- answers ----
function table(t){
  const c=el('div','card'),s=el('div','scroll'),tb=el('table'),h=el('tr'),isNum=v=>typeof v==='number';
  c.append(el('b','',t.title),el('p','mute',t.rows.length+(t.rows.length===1?' row':' rows')));s.tabIndex=0;
  t.columns.forEach((x,i)=>h.append(el('th',t.rows.length&&isNum(t.rows[0][i])?'num':'',x)));tb.append(h);
  t.rows.forEach(r=>{const tr=el('tr');r.forEach(v=>tr.append(el('td',isNum(v)?'num':'',v==null?'-':/^\d{4}-\d\d-\d\dT[\d:]+Z$/.test(v)?when(v):v)));tb.append(tr)});
  s.append(tb);c.append(s);return c;
}
function file(f){
  const a=el('a','card file'),d=el('div');a.href='/api/reports/'+f.id;d.append(el('b','',f.filename));
  if(f.created_at)d.append(el('p','mute',when(f.created_at)+(f.sensitive?'. Contains payslip data, so it cannot be emailed.':'')));
  a.append(icon('file'),d,el('span','ghost','Download'));return a;
}
// The same draft can be on both Chat and Approvals, so a decision made on one page updates every copy of the card.
const cards=id=>document.querySelectorAll('[data-action="'+id+'"]');
function settle(id,kind,text,at=when(Date.now())){
  const [verb,color]={approved:['You approved this ','accent'],cancelled:['You cancelled this ','mute'],failed:['There was a problem with this ','bad'],handled:['You already handled this ','mute']}[kind];
  cards(id).forEach(c=>{
    if(!c.querySelector('.row'))return;
    c.style.setProperty('--c','var(--'+color+')');c.querySelector('.row').remove();
    c.firstChild.textContent=verb+c.dataset.noun;
    const r=el('div','decision');r.append(el('span','tag',{approved:'Approved',cancelled:'Cancelled',failed:'Failed',handled:'Handled'}[kind]),el('span','',text),el('span','mute',at));c.append(r)});
}
// Shows a decision made earlier, on Chat and on Approvals.
function settled(a){
  const at=a.decided_at?when(a.decided_at):'';
  if(a.status==='done')settle(a.id,'approved',a.note||'Done.',at);
  if(a.status==='cancelled')settle(a.id,'cancelled','Nothing was sent.',at);
  if(a.status==='failed')settle(a.id,'failed',a.note||'',at);
  if(a.status==='sending')settle(a.id,'handled','Sending was started but not finished. Check your Sent folder.',at);
}
async function decide(id,what){
  const set=(off,text)=>cards(id).forEach(c=>{c.querySelectorAll('button').forEach(b=>b.disabled=off);c.querySelector('.row .mute').textContent=text});
  set(true,'Working...');
  try{const res=await api('/api/actions/'+id+'/'+what,{});settle(id,what==='cancel'?'cancelled':'approved',what==='cancel'?'Nothing was sent.':res.message)}
  catch(e){
    // TypeError means no answer from the server. Trying again is safe: the server handles each draft only once.
    if(e instanceof TypeError)return set(false,'Could not reach the app. Check that it is running, then try again.');
    settle(id,/already handled/.test(e.message)?'handled':'failed',e.message)}
  // Update the counters, but leave the cards in place so the result can be read.
  const t=tab;tab='';await refresh();if(!tab)tab=t;
}
function action(a){
  const c=el('div','card draft'),mail=a.tool==='send_email',x=a.args,d=el('dl'),row=(k,v)=>{if(v)d.append(el('dt','',k),el('dd','',v))};
  c.dataset.action=a.id;c.dataset.noun=mail?'email':'meeting';
  c.append(el('b','',mail?'Check this email before it is sent':'Check this meeting before it is created'));
  row('From',(x.from||'')+(x.simulated?' (simulated, nothing will really be sent)':''));row('To',(x.to||x.attendees).join(', '));if((x.outside||[]).length){row('Check',x.outside.join(', ')+(x.outside.length>1?' are':' is')+' outside your company. Make sure the address is right.');d.lastChild.className='warn'}row('Subject',x.subject||'(no subject)');
  if(!mail)row('When',x.start.replace('T',' ')+' to '+x.end.replace('T',' ')+' (India time)');
  if(!mail&&x.video_link)row('Video link',(x.account==='gmail'?'Google Meet':'Teams')+', if the account supports it');
  row('Message',x.body);row('Attachment',x.attachment);if(a.created_at)row('Prepared',when(a.created_at));
  const yes=el('button','solid',mail?'Confirm and send':'Confirm and create'),no=el('button','ghost','Cancel'),r=el('div','row');
  yes.onclick=()=>decide(a.id,'confirm');no.onclick=()=>decide(a.id,'cancel');r.append(yes,no,el('span','mute'));c.append(d,r);return c;
}
function tokens(steps,failed){
  const d=el('details'),sum=k=>steps.reduce((t,s)=>t+(s[k]||0),0),p=(x,c='')=>d.append(el('p',c,x));
  if(!steps.length){d.append(el('summary','','Tokens used: '+(failed?'none reported':'0')));p(failed?'The AI service refused or failed on the first step and reported no tokens.':'No AI model was used for this answer.');return d}
  d.append(el('summary','','Tokens used: '+num(sum('input')+sum('output'))));
  const t=el('table'),row=(tag,...v)=>{const r=el('tr');v.forEach((x,i)=>r.append(el(tag,i?'num':'',x)));t.append(r)};
  row('th','AI step','Input','Output','Of which thinking','Total');
  steps.forEach((s,i)=>row('td',(i+1)+'. '+s.step,num(s.input),num(s.output),num(s.thinking||0),num(s.input+s.output)));
  row('th','Total',num(sum('input')),num(sum('output')),num(sum('thinking')),num(sum('input')+sum('output')));d.append(t);
  p('Input: your question, earlier chat, instructions, tool list and data read. Output: the AI\'s thinking, tool choices and answer.');
  const missing=steps.filter(s=>s.reported===false).length;
  if(sum('retries'))p('Automatic retries: '+sum('retries')+'. The AI service reports no tokens for failed tries.');
  if(missing)p('The AI service gave no token count for '+missing+' step(s), so the real total is higher.','warn');
  if(failed)p('This question failed after these steps. The failed step reported no tokens.','warn');
  return d;
}
// Fills one answer. Used for a new answer and for a saved chat.
function answer(turn,r){
  const b=el('div','bubble'+(r.error?' bad':''),r.error||r.reply);turn.replaceChildren(b);
  if(r.error){if(r.usage)turn.append(tokens(r.usage,true));return}
  turn.append(...r.tables.map(table),...r.files.map(file),...r.actions.map(action),tokens(r.usage));
}
// ---- saved chats ----
function phone(){return matchMedia('(max-width:860px)').matches}
function listOpen(on){$('history').hidden=!on;$('hist').setAttribute('aria-expanded',on)}
$('hist').onclick=()=>listOpen($('history').hidden);
async function loadChats(){
  let list;try{list=await api('/api/chats')}catch{return[]}
  $('chats').replaceChildren(...(list.length?list.map(c=>{
    const r=el('div','chat'),o=el('button','open'),x=el('button','bin');o.append(el('span','',c.title),el('small','',when(c.updated_at)));
    if(c.id===chat)r.setAttribute('aria-current','true');
    x.title='Delete this chat';x.setAttribute('aria-label','Delete chat: '+c.title);x.append(icon('bin'));
    o.onclick=()=>openChat(c.id);
    x.onclick=async()=>{
      if(!confirm('Delete this chat? It cannot be undone.\n\nReports, approvals and the Activity log are kept.'))return;
      try{await api('/api/chats/'+encodeURIComponent(c.id)+'/delete',{})}catch(e){alert(e.message)}
      if(c.id===chat)newChat();loadChats()};
    r.append(o,x);return r}):[el('p','mute','Your saved chats will appear here.')]));
  return list;
}
async function openChat(id,stay){
  if(busy)return;const n=++opening;let c;
  try{c=await api('/api/chats/'+encodeURIComponent(id))}catch(e){if(!stay)alert(e.message);loadChats();return}
  if(n!==opening)return;
  newChat(id);earlier=c.turns.length;$('nochat').hidden=!!earlier;
  c.turns.forEach(t=>{
    const turn=el('div','turn');$('msgs').append(el('div','me',t.question),turn);answer(turn,t.answer);
    (t.answer.actions||[]).forEach(settled)});
  toEnd=true;if(!stay||tab==='chat')show('chat');loadChats();
}
async function ask(q){
  if(busy||!me||!me.modules.length)return;
  busy=true;opening++;$('history').inert=true;$('go').disabled=$('fresh').disabled=$('who').disabled=true;show('chat');$('nochat').hidden=true;$('q').value='';
  const mine=el('div','me',q),turn=el('div','turn'),b=el('div','bubble typing');b.append(el('i'),el('i'),el('i'));b.setAttribute('aria-label','Working');turn.append(b);$('msgs').append(mine,turn);$('fresh').hidden=false;$('log').scrollTop=$('log').scrollHeight;
  try{const r=await api('/api/chat',{text:q,chat,earlier});earlier++;answer(turn,r)}
  catch(e){answer(turn,{error:e.message,usage:e.usage})}
  busy=$('history').inert=false;$('go').disabled=$('fresh').disabled=$('who').disabled=false;if(tab==='chat'){mine.scrollIntoView({block:'start'});$('q').focus()}refresh();loadChats();
}
function newChat(id){
  opening++;chat=id||Date.now()+'-'+Math.random().toString(36).slice(2);
  try{sessionStorage.setItem('chat',chat)}catch{} // so a refresh reopens the same chat
  earlier=0;$('msgs').replaceChildren();$('nochat').hidden=false;$('fresh').hidden=true}
$('f').onsubmit=e=>{e.preventDefault();const q=$('q').value.trim();if(q)ask(q)};
$('fresh').onclick=()=>{newChat();if(phone())listOpen(false);refresh();loadChats()};
const QUICK=[['mail','coral','Check my mail','Summarise my important emails from today']],
 HRMS_QUICK=[['users','accent','Absent today','Who is absent today?'],
  ['chart','blue','Late employees','Who was late more than 5 times? Make an Excel'],['clock','warn','Pending leave','Show pending leave requests as a PDF'],
  ['home','accent','Most regular','Who marks attendance most regularly?'],['file','violet','Payslip totals','Show payslip totals']],
 MAIL_QUICK=[['chat','blue','Needs a reply','Which unread emails from the last 7 days need my reply?'],['cal','accent','My meetings','What meetings do I have in the next 7 days?']];
function quick(){
  $('quick').replaceChildren(...[...QUICK,...(me.hrms?HRMS_QUICK:MAIL_QUICK)].map(([i,c,t,q])=>{
    const b=el('button'),n=el('i');b.style.setProperty('--c','var(--'+c+')');b.style.setProperty('--cs',c==='accent'?'color-mix(in srgb,var(--accent) 13%,transparent)':'var(--'+c+'-s)');
    n.append(icon(i));b.append(n,el('b','',t),el('small','',q));b.onclick=()=>ask(q);return b}));
  $('q').placeholder=me.hrms?'Ask about attendance, leave, payslips or your mail':'Ask about your mail, meetings or attachments';
}
$('who').onchange=async()=>{await api('/api/login',{user:$('who').value});newChat();data.drafts=[];data.decided=[];await load();show('home')};
(async()=>{
  let last='';try{last=sessionStorage.getItem('chat')}catch{}
  newChat();show('home');
  (await api('/api/users')).forEach(u=>{const o=el('option','',u.name+' - '+u.role.replace('_',' '));o.value=u.id;$('who').append(o)});
  try{await api('/api/me')}catch{await api('/api/login',{user:'asha'})}
  await load();
  if(last&&me&&me.modules.length&&(await loadChats()).some(c=>c.id===last))openChat(last,true)})();
