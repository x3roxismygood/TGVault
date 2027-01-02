import { bytesToHex as hex } from "@noble/hashes/utils.js";
import { answer, archiveInfo, passkey, passwordKey, recover, restore, signingKey, unlock } from "./keys.mjs";

const form = document.querySelector("#wizard");
const dialog = document.querySelector("dialog");
const modal = dialog.querySelector("form");
const dark = matchMedia("(prefers-color-scheme: dark)");
const languages = { "es-ES":"Español", "eu-ES":"Euskara", "en-US":"English", "fr-FR":"Français",
  "de-DE":"Deutsch", "it-IT":"Italiano", "pt-BR":"Português", "ar-AR":"العربية", "zh-CN":"简体中文",
  "zh-TW":"繁體中文", "ja-JP":"日本語", "ko-KR":"한국어", "pl-PL":"Polski", "ru-RU":"Русский" };
const options = {index_sync:["sync","syncHelp"], verify_upload:["verifyUpload","verifyUploadHelp"],
  verify_download:["verifyDownload","verifyDownloadHelp"], auto_update:["updateAuto","autoHelp"]};
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const button = (key, action, primary=false) => '<button type="button" data-do="'+action+'" class="'+(primary?"primary":"")+'">'+esc(t[key])+'</button>';
const submit = key => '<button class="primary">'+esc(t[key])+'</button>';
const footer = buttons => "<footer>"+buttons+"</footer>";
const note = key => "<p>"+esc(t[key])+"</p>";
const input = (label,name,attrs="",type="text") => '<label>'+esc(t[label] || label)+'<input name="'+name+'" type="'+type+'" '+attrs+'></label>';
const secret = (label,name,attrs="required") => '<label for="field-'+name+'">'+esc(t[label] || label)+'</label><div class="secret"><input type="password" id="field-'+name+'" name="'+name+'" '+attrs+'><button type="button" data-do="reveal" aria-label="'+esc(t.reveal)+'" aria-pressed="false"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M2 12Q12 -4 22 12Q12 28 2 12Z"/><circle cx="12" cy="12" r="3"/></svg></button></div>';
const check = (key,name,help,checked=false) => '<label><input type="checkbox" name="'+name+'" '+(checked?'checked':'')+'><span>'+esc(t[key])+'<small>'+esc(t[help])+'</small></span></label>';
const choice = (key,name,value,help,checked) => '<label><input required type="radio" name="'+name+'" value="'+esc(value)+'" '+(checked?'checked':'')+'><span>'+esc(key)+'<small>'+esc(help)+'</small></span></label>';
const select = (name,values,current) => '<select name="'+name+'">'+Object.entries(values).map(([v,label])=>'<option value="'+esc(v)+'" '+(v===current?'selected':'')+'>'+esc(label)+'</option>').join("")+'</select>';

let t, state, timer, archive, selected, running=false;
let locale = Object.keys(languages).find(x => x===navigator.language) ||
  Object.keys(languages).find(x => x.startsWith(navigator.language.split("-")[0]+"-")) || "es-ES";
let theme="auto";
function appearance() {
  document.documentElement.dataset.theme=theme;
  document.querySelector("header img").src="/brand/"+(theme==="auto"?(dark.matches?"dark":"light"):theme)+".svg";
}
dark.addEventListener("change",appearance);

async function translate(code) {
  locale=code;
  t=await (await fetch("/setup/lang/"+code,{cache:"no-store"})).json();
  document.documentElement.lang=code;
  document.documentElement.dir=code==="ar-AR"?"rtl":"ltr";
}
async function call(action,data={}) {
  const binary=action==="unlock";
  const response=await fetch("/setup/"+action,{method:"POST",cache:"no-store",redirect:"error",
    headers:{"X-TGV-Setup":"1","Content-Type":binary?"application/octet-stream":"application/json"},
    body:binary?data:JSON.stringify(data)});
  if (response.ok && binary && !data) return new Uint8Array(await response.arrayBuffer());
  const info=await response.json().catch(()=>({}));
  if (!response.ok || (info.error && action!=="state")) {
    if(info.stage && info.stage!==state?.stage) await show(info);
    if (response.status===401) {
      dialog.close();
      show(await call("state"));
    }
    const error=info.error==="wait"?t.waitTelegram+" "+info.wait:t[info.error];
    throw Error(error || ({401:t.renewAuth,403:action==="claim"?t.renewAuth:t.badLoginCode,409:t.conflictDB,429:t.limit})[response.status] || t.setupError);
  }
  return info;
}

function view(n,title,content,action) {
  clearTimeout(timer);
  if (dialog.open) dialog.close();
  document.querySelector("header span").textContent=t.step+" "+n+" / 7";
  document.querySelector("progress").value=n;
  form.nextElementSibling.textContent="";
  form.dataset.action=action || "";
  form.innerHTML='<h1 tabindex="-1">'+esc(t[title])+"</h1>"+content;
  form.querySelector("h1").focus({preventScroll:true});
}
function popup(title,content,action) {
  modal.dataset.action=action;
  modal.innerHTML="<h2>"+esc(t[title])+"</h2>"+content;
  modal.nextElementSibling.textContent="";
  if (!dialog.open) dialog.showModal();
}
function welcome(){
  view(1,"welcome",note("invitation")+note("needs")+'<div class="row"><label>'+esc(t.lang)+
    select("language",languages,locale)+'</label><label>'+esc(t.theme)+select("theme",
      Object.fromEntries(["auto","light","dark"].map(k=>[k,t[k]])),theme)+'</label></div>'+
    footer(['<a target="_blank" rel="noopener noreferrer" href="https://github.com/x3roxismygood/TGVault#inicio-rápido">'+esc(t.guide)+'</a>',submit("begin")].join("")),"begin");
}
function account(register) {
  view(2,register?"admin":"continueSetup",note("separate")+
    input("userName","username",'required maxlength="64" autocomplete="username"')+
    secret("loginPassword","password",register?'required minlength="12" maxlength="256" autocomplete="new-password"':'required autocomplete="current-password"')+
    (register?'<meter max="4" value="0" aria-label="'+esc(t.strength)+'"></meter>'+note("passwordLength")+
      secret("repeatPassword","repeat",'required autocomplete="new-password"'):input("code","code",'autocomplete="one-time-code"'))+
    footer(button("returnStep","welcome")+submit("nextStep")),register?"admin":"login");
}
function api(){
  view(3,"api",'<details><summary>'+esc(t.getApi)+'</summary>'+note("apiHelp")+
    '<a href="https://my.telegram.org/" target="_blank" rel="noopener noreferrer">my.telegram.org</a></details>'+
    input("Telegram API ID","api_id",'required min="1" max="2147483647" step="1" inputmode="numeric"',"number")+
    secret("Telegram API Hash","api_hash",'required pattern="[0-9a-fA-F]{32}" autocomplete="off"')+
    (!state.factor?button("enable","enroll"):"")+footer(button("returnStep","welcome")+submit("nextStep")),"api");
}
function phone(){
  const prefixes={ES:34,US:1,CA:1,GB:44,DE:49,FR:33,IT:39,PT:351,MX:52,AR:54,CL:56,CO:57,PE:51,VE:58,CU:53,BR:55,EC:593,UY:598,GT:502,CR:506,PA:507,BO:591,PY:595,SV:503,HN:504,NI:505,DO:1,CN:86,TW:886,JP:81,KR:82,RU:7,PL:48,IN:91,AU:61,NL:31,BE:32,CH:41,AT:43,MA:212,EG:20,TR:90,AE:971};
  const countries=new Intl.DisplayNames(locale,{type:"region"});
  view(4,"linkTelegram",'<div class="row">'+input("prefix","prefix",'required value="+34" list="dial" pattern="\\+[1-9][0-9]{0,2}"',"tel")+
    input("phoneNumber","number",'required autocomplete="tel-national"',"tel")+'</div><datalist id="dial">'+
    Object.entries(prefixes).map(([country,prefix])=>'<option value="+'+prefix+'">'+esc(countries.of(country))+'</option>').join("")+"</datalist>"+footer(button("returnStep","cancel")+submit("sendCode")),"phone");
}
function link(){
  let body="",action;
  switch(state.stage){
    case "code": body=input("smsCode","code",'required autocomplete="one-time-code" inputmode="numeric"'); action="code"; break;
    case "password": body=secret("tgPassword","password",'required autocomplete="off"'); action="password"; break;
    case "qr":
      body=note("scanPhone")+(state.qr?'<img class="qr" alt="QR" src="data:image/png;base64,'+esc(state.qr)+'">':note("loading"))+
        footer(button("cancel","cancel")+button("refreshQR","qr"));
      break;
    case "linked":
      body="<p>"+esc(state.account)+" "+esc(state.suffix?"•••• "+state.suffix:"")+"</p>"+
        footer(button("changeAccount","unlink")+button(state.loaded?"nextStep":"searchDB","search",true));
      break;
    default: body=note("scanPhone")+footer(button("returnStep","apiForm")+button("byPhone","phoneForm")+button("scanQR","qr",true));
  }
  if(action) body+=footer(button("cancel","cancel")+submit("nextStep"));
  view(4,"linkTelegram",body,action);
  if(state.stage==="qr") timer=setTimeout(()=>run("poll"),1500);
}
function pick() {
  const list=state.databases,one=list.length===1;
  selected=one?list[0]:null;
  view(5,"dbTitle",footer(button("returnStep","link")+button("searchDB","search")+button("newDB","newForm",true)));
  if (!list.length) return create();
  popup(one?"foundOne":"foundMany",(one?note("foundText"):"")+list.map(m=>choice(m.name,"message",m.message,
    new Date(m.time*1000).toLocaleString(locale)+" - "+new Intl.NumberFormat(locale,{style:"unit",unit:"byte"}).format(m.size)+" - "+m.id.slice(0,8),one)).join("")+
    footer(button("returnStep","close")+button("startFresh","newForm")+submit("restoreCopy")),"restore");
}
function create(){
  const names=state.databases.map(m=>m.name.toLowerCase());
  let name="tgvault.db.tgv";
  for(let n=2;names.includes(name);n++) name="tgvault "+n+".db.tgv";
  popup("newDB",(selected?note("preserveDB"):"")+input("dbName","name",'required maxlength="240" value="'+name+'"')+note("nameHelp")+
    (selected?check("deleteDB","delete","deleteRisk")+'<div hidden id="confirm">'+note("confirmName")+"<b>"+esc(selected.name)+"</b>"+input("dbName","confirmation")+"</div>":"")+
    footer(button("returnStep","close")+submit("createDB")),"new");
}

function keyFields(method,creating){
  if(method==="passkey") return note("passkeyHelp")+(creating?
    choice(t.createKey,"passkey","create",t.createHelp,true)+choice(t.reuseKey,"passkey","reuse",t.reuseHelp,false):"");
  if(method==="password") return note(creating?"choose":"enter")+secret("password","pass",'required minlength="14" autocomplete="off"')+
    (creating?secret("repeat","repeat",'required autocomplete="off"'):"");
  return note(method==="ssh"?"sshHelp":"legacyHelp")+input(method==="ssh"?"privateKey":"legacy","file","required","file")+
    (method==="ssh"?"":secret("filePassword","pass",'autocomplete="off"'));
}
function security(){
  const locked=state.restored || state.mode!=="standard";
  const modes=["standard","enhanced","maximum"];
  view(6,"safety",(locked?"<b>"+esc(t[state.mode])+"</b>":
    modes.map((m,i)=>choice(t[m],"mode",m,t[["setupStandard","setupEnhanced","setupMaximum"][i]],!i)).join("")+
    '<div id="method"></div><div id="material"></div>')+
    Object.entries(options).map(([key,[title,help]])=>check(title,key,help,state.preferences[key])).join("")+
    (state.autoStart?note("serviceAuto"):"")+(state.delete?check("preserveDB","keep","deleteRisk"):"")+footer(submit("nextStep")),"preferences");
  if(state.delete) form.elements.index_sync.disabled=true;
}
function summary(){
  const labels=[["userName",state.username],["tgAccount",state.account],["dbTitle",state.name+" ("+t[state.restored?"recovered":"newCatalog"]+")"],["title",t[state.mode]],["service",t.online]];
  view(7,"summary",labels.map(([k,v])=>"<p>"+esc(t[k])+": <strong>"+esc(v)+"</strong></p>").join("")+
    Object.entries(options).map(([k,[title]])=>'<p><input disabled class="flag" type="checkbox" '+(state.preferences[k]?"checked":"")+"> "+esc(t[title])+"</p>").join("")+
    (state.delete?note("deleteRisk")+check("deleteDB","confirm","confirmName")+"<b>"+esc(state.delete.name)+"</b>":"")+
    footer(button("returnStep","security")+submit("finishSetup")),"finish");
}
async function readKey(method,fields,creating) {
  if(method==="password"){
    if(creating && fields.pass.value!==fields.repeat.value) throw Error(t.mismatch);
    return passwordKey(fields.pass.value,creating?state.id:archiveInfo(archive).instance);
  }
  if(method==="passkey")return passkey(creating && fields.passkey.value==="create");
  const file=fields.file.files[0];
  if(!file || file.size>16384) throw Error(t.selectKey);
  const bytes=new Uint8Array(await file.arrayBuffer());
  try {
    if(method==="legacy"){
      if(bytes.length===32)return {master:hex(bytes)};
      return recover(bytes,fields.pass.value);
    }
    const source=new TextDecoder().decode(bytes);
    if(!source.trim().startsWith("-----BEGIN OPENSSH PRIVATE KEY-----")) throw Error(t.selectSSH);
    return await unlock(source,"");
  } finally {bytes.fill(0)}
}
function clear(pair){
  pair?.secretKey?.fill(0);
  pair?.blockKey?.fill(0);
  pair?.proof?.fill(0);
  if(pair)delete pair.master;
}
async function preferences(fields){
  const mode=fields.mode?.value || state.mode;
  if(mode!==state.mode){
    const method=mode==="enhanced"?"password":fields.method.value;
    const signer=signingKey();
    let pair;
    try {
      pair=await readKey(method,fields,true);
      const challenge=await call("challenge",{action:"activate",mode,method,public:hex(pair.publicKey),
        signer:signer.publicKey,instance:pair.instance});
      state=await call("proof",await answer(challenge,null,pair));
    } finally {clear(pair);clear(signer)}
  }
  const prefs=Object.fromEntries(Object.keys(options).map(k=>[k,fields[k].checked]));
  await show(await call("preferences",{mode,...prefs,keep:!!fields.keep?.checked}));
}
async function show(snapshot) {
  state=snapshot;
  if(state.language && state.language!==locale)await translate(state.language);
  if(state.theme)theme=state.theme;
  appearance();
  switch(state.stage){
    case "admin": return account(true);
    case "login":return account(false);
    case "ticket":return view(1,"ticket",note("ticketHelp")+secret("ticket","ticket",'required autocomplete="off"')+footer(button("returnStep","welcome")+submit("nextStep")),"claim");
    case "api":return api();
    case "security":return security();
    case "summary":return summary();
    case "restore": {
      archive=await call("unlock",null);
      return view(5,"restoreCopy",note("restoreHelp")+keyFields(archiveInfo(archive).method,false)+footer(button("returnStep","back")+submit("openKey")),"unlock");
    }
    case "linked":
      if(state.loaded)return pick();
      link();
      form.querySelector("[data-do=search]").disabled=true;
      try {state=await call("search")}
      finally {link()}
      return;
  }
  link();
  if (state.error) error(Error(state.error==="wait"?t.waitTelegram+" "+state.wait:state.error));
}
async function dispatch(action,source){
  const fields=source.elements, data=Object.fromEntries(new FormData(source));
  switch(action){
    case "welcome": return welcome();
    case "begin": return show(state);
    case "apiForm":return api();
    case "phoneForm":return phone();
    case "security":return security();
    case "link":return link();
    case "back":archive=null;return show(await call("back"));
    case "search":
      if(state.loaded && form.querySelector("[data-do=unlink]"))return pick();
      return show(await call("search"));
    case "close":return dialog.close();
    case "newForm":return create();
    case "admin": return show(await call(action,{...data,language:locale,theme}));
    case "login":case "api": {
      const current=await call(action,data);
      if(current.stage==="link")return show(await call("resume"));
      return show(current);
    }
    case "enroll": {
      const {qr,secret}=await call(action);
      return popup("twoFactor",note("scan")+'<img class="qr" alt="QR" src="data:image/png;base64,'+esc(qr)+'"><details><summary>'+esc(t.manual)+'</summary>'+esc(secret)+'</details>'+
        input("authCode","code",'required inputmode="numeric" autocomplete="one-time-code"')+footer(button("cancel","close")+submit("confirmCode")),"enable");
    }
    case "enable": {
      const info=await call(action,data);
      return popup("codes",note("saveCodes")+"<pre>"+info.codes.map(esc).join("\n")+"</pre>"+footer(button("nextStep","close",true)));
    }
    case "phone":return show(await call("phone",{phone:data.prefix+data.number.replace(/[\s-]/g,"")}));
    case "poll":return show(await call("state"));
    case "new":
      if(selected && fields.delete.checked && data.confirmation!==selected.name)throw Error(t.confirmName);
      if(state.databases.some(m=>m.name.toLowerCase()===data.name.toLowerCase()))throw Error(t.duplicateName);
      return show(await call("new",{name:data.name,message:selected?.message,delete:!!fields.delete?.checked,confirmation:data.confirmation}));
    case "restore": {
      const progress=document.createElement("progress");
      source.append(progress);
      const poll=setInterval(async ()=>{
        const {progress:bytes}=await call("progress").catch(()=>({}));
        if(bytes){progress.max=bytes[1];progress.value=bytes[0]}
      },450);
      try {return await show(await call("restore",{message:Number(data.message)}))}
      finally {clearInterval(poll);progress.remove()}
    }
    case "unlock": {
      let pair,body;
      try {
        pair=await readKey(archiveInfo(archive).method,fields,false);
        body=await restore(pair,archive);
        const snapshot=await call("unlock",body);
        archive=null;
        return show(snapshot);
      } finally {clear(pair);body?.fill(0)}
    }
    case "preferences":return preferences(fields);
    case "finish": {
      if(state.delete&&!fields.confirm.checked)throw Error(t.deleteRisk);
      const info=await call("finish",{confirm:state.delete?.name});
      localStorage.setItem(info.storage,JSON.stringify({current:"owner",sessions:{owner:info.session},anonymousSettings:{}}));
      for(let i=0;i<60;i++){
        await new Promise(resolve=>setTimeout(resolve,300));
        const ping=await fetch("/api/v4/site/ping",{cache:"no-store"}).then(r=>r.json()).catch(()=>null);
        if(ping?.code===0)break;
      }
      location.replace("/home");
      return;
    }
    default:return show(await call(action,["code","password","claim"].includes(action)?data:{}));
  }
}
function error(err){
  const hint=[...Object.values(t),t.waitTelegram].find(x=>typeof x==="string" && x===err.message);
  (dialog.open?modal:form).nextElementSibling.textContent=hint || t[err.message] ||
    (err.message?.startsWith(t.waitTelegram)?err.message:t.setupError);
}
async function run(action,source=form){
  if(running)return;
  running=true;
  const buttons=source.querySelectorAll("button");
  buttons.forEach(b=>b.disabled=true);
  source.setAttribute("aria-busy","true");
  source.nextElementSibling.textContent="";
  try {await dispatch(action,source)}
  catch(e){error(e)}
  finally {
    buttons.forEach(b=>b.disabled=false);
    source.removeAttribute("aria-busy");
    running=false;
  }
}
document.addEventListener("submit",e=>{e.preventDefault();run(e.target.dataset.action,e.target)});
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-do]");
  if(!b)return;
  if(b.dataset.do==="reveal"){
    const input=b.previousElementSibling;
    input.type=input.type==="password"?"text":"password";
    b.setAttribute("aria-pressed",input.type==="text");
  } else run(b.dataset.do,b.form);
});
document.addEventListener("change",async e=>{
  const {name,value,checked}=e.target;
  if(name==="language"){await translate(value);welcome()}
  if(name==="theme"){theme=value;appearance()}
  if(name==="message")selected=state.databases.find(m=>m.message===Number(value));
  if(name==="keep"){
    form.elements.index_sync.disabled=!checked;
    if(!checked)form.elements.index_sync.checked=true;
  }
  if(name==="delete"){modal.querySelector("#confirm").hidden=!checked;modal.elements.confirmation.required=checked}
  if(name==="mode"){
    form.querySelector("#method").innerHTML=value==="maximum"?'<label>'+esc(t.method)+select("method",{ssh:t.ssh,passkey:t.passkey},"ssh")+"</label>":"";
    form.querySelector("#material").innerHTML=value==="standard"?"":keyFields(value==="maximum"?"ssh":"password",true);
  }
  if(name==="method")form.querySelector("#material").innerHTML=keyFields(value,true);
});
form.addEventListener("input",()=>{
  if(form.dataset.action!=="admin")return;
  const pw=form.elements.password.value,repeat=form.elements.repeat;
  form.querySelector("meter").value=Number(pw.length>=8)+Number(pw.length>=12)+Number(pw.length>=16)+Number(/\d/.test(pw)&&/[^\w]/.test(pw));
  repeat.setCustomValidity(repeat.value && pw!==repeat.value?t.mismatch:"");
});
dialog.addEventListener("close",()=>{modal.replaceChildren();modal.nextElementSibling.textContent=""});
dialog.addEventListener("cancel",e=>{if(running)e.preventDefault()});
export async function start(ticket){
  try{
    await translate(locale);
    appearance();
    state=await call("state");
    if(ticket && state.stage==="ticket")state=await call("claim",{ticket});
    if(["ticket","admin","login"].includes(state.stage))welcome();
    else if(state.stage==="link")await show(await call("resume"));
    else await show(state);
  }catch(e){if(state)await show(state);error(e)}
}
