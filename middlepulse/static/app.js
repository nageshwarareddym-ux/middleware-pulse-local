"use strict";
const $=id=>document.getElementById(id);
const state={snapshot:null,signature:null,selected:null,history:[],historyId:0,historySignature:null,loading:false,editing:null,deleting:null};
const names={up:"Healthy",degraded:"Degraded",down:"Down",pending:"Pending",paused:"Paused"};
const colors={up:"#379677",degraded:"#d69a42",down:"#c95c69"};
const formatter=new Intl.NumberFormat("en");
const safe=value=>value==null?"":String(value);
function el(tag,cls,value){const n=document.createElement(tag);if(cls)n.className=cls;if(value!==undefined)n.textContent=safe(value);return n;}
function statusOf(m){return !m.enabled?"paused":m.latest?.status||"pending";}
function statusPill(status){const p=el("span","status "+status);p.append(el("i","dot "+status),document.createTextNode(names[status]||status));return p;}
function pct(value){return value==null?"—":Number(value).toFixed(value===100||value===0?0:1)+"%";}
function duration(value){return value==null?"—":formatter.format(Math.round(value))+" ms";}
function tlsDays(check){return check?.tls_days_remaining==null?"—":Math.max(0,Math.floor(check.tls_days_remaining))+" d";}
function timestamp(value){return value?value.replace("T"," ").replace(/Z$/,""):"—";}
function latest(){return state.snapshot?.monitors.find(m=>m.id===state.selected);}
function notice(message,error=false){$("notice").textContent=message;$("notice").hidden=!message;$("notice").classList.toggle("error",error);}
async function request(url,body){
  const response=await fetch(url,body===undefined?{cache:"no-store"}:{method:"POST",headers:{"Content-Type":"application/json","X-Middleware-Pulse":"1"},body:JSON.stringify(body)});
  const data=await response.json();
  if(!response.ok)throw new Error(data.error||"Request failed.");
  return data;
}
function renderMetrics(){
  const s=state.snapshot?.summary;
  for(const id of ["total","up","degraded","down"])$(id).textContent=s?formatter.format(s[id]):"—";
  $("pending-paused").textContent=s?formatter.format(s.pending)+" pending · "+formatter.format(s.paused)+" paused":"Endpoints configured";
  $("availability").textContent=pct(s?.availability_pct);
  $("samples").textContent=s?formatter.format(s.available_24h)+"/"+formatter.format(s.samples_24h)+" available checks · 24h":"Retained checks · 24h";
  $("checking-count").textContent=state.snapshot?.running_checks?state.snapshot.running_checks+" in progress":"";
}
function renderMonitors(){
  const monitors=state.snapshot?.monitors||[],level=$("status-filter").value,q=$("search").value.trim().toLowerCase();
  const filtered=monitors.filter(m=>(!level||statusOf(m)===level)&&(!q||(m.name+" "+m.url).toLowerCase().includes(q)));
  const root=$("monitor-rows"); root.replaceChildren();
  $("monitor-count").textContent=formatter.format(filtered.length)+" of "+formatter.format(monitors.length)+" monitors";
  $("monitor-footer").textContent=monitors.length?"Select a service to view check history.":"Add an endpoint or load the local demo.";
  if(!filtered.length){const row=el("tr"),cell=el("td","empty-state",monitors.length?"No monitors match your filters.":"No monitors configured. Add a health endpoint to begin monitoring.");cell.colSpan=6;row.append(cell);root.append(row);return;}
  for(const m of filtered){
    const row=el("tr",m.id===state.selected?"selected":"");
    const cell=el("td"),button=el("button","endpoint-button",m.name);button.type="button";button.title=m.name;button.setAttribute("aria-pressed",String(m.id===state.selected));
    button.addEventListener("click",()=>selectMonitor(m.id));cell.append(button,el("span","endpoint-url",m.url));
    const statusCell=el("td");statusCell.append(statusPill(statusOf(m)));if(m.checking)statusCell.append(el("span","status-checking","Checking…"));
    const http=el("td",null,m.latest?.http_status??"—");
    const latency=el("td",null,duration(m.latest?.latency_ms));
    const tls=el("td",null,m.url.startsWith("https:")?tlsDays(m.latest):"HTTP");
    const availability=el("td",null,pct(m.availability_pct));availability.title=m.available_24h+" of "+m.samples_24h+" retained checks met criteria";
    row.append(cell,statusCell,http,latency,tls,availability);root.append(row);
  }
}
function renderDetail(){
  const m=latest();$("detail").hidden=!m;
  if(!m)return;
  $("detail-name").textContent=m.name;$("detail-url").textContent=m.url;
  $("detail-status").replaceChildren(statusPill(statusOf(m)));
  if(m.checking)$("detail-status").append(el("span","status-checking","Check running…"));
  $("detail-settings").textContent="Every "+m.interval_seconds+" s · timeout "+m.timeout_seconds+" s · expected HTTP "+m.expected_min+"–"+m.expected_max;
  $("detail-http").textContent=m.latest?.http_status??"—";
  $("detail-reason").textContent=m.latest?.reason||"No completed check";
  $("detail-duration").textContent=duration(m.latest?.latency_ms);
  $("detail-tls").textContent=m.url.startsWith("https:")?tlsDays(m.latest):"HTTP";
  $("detail-tls-date").textContent=m.latest?.tls_expires_at?"Expires "+timestamp(m.latest.tls_expires_at)+" UTC":m.url.startsWith("https:")?"No verified certificate data":"Not applicable";
  $("detail-availability").textContent=pct(m.availability_pct);
  $("detail-samples").textContent=m.available_24h+" of "+m.samples_24h+" retained checks available";
  $("pause").textContent=m.enabled?"Pause":"Resume";
  $("check-now").disabled=!!m.checking;
  $("export-selected").href="/api/export?id="+encodeURIComponent(m.id);
}
function renderHistory(){
  const history=state.history,root=$("history-rows");root.replaceChildren();
  for(const check of history.slice(0,15)){
    const row=el("tr"),status=el("td");status.append(statusPill(check.status));row.append(el("td",null,timestamp(check.checked_at)),status,el("td",null,check.http_status??"—"),el("td",null,duration(check.latency_ms)),el("td",null,check.reason));root.append(row);
  }
  if(!history.length){const row=el("tr"),cell=el("td","empty-state","No completed checks yet for this configuration.");cell.colSpan=5;row.append(cell);root.append(row);}
  const strip=$("history-strip");strip.replaceChildren();
  for(const check of history.slice(0,60).reverse()){const marker=el("span","history-pip "+check.status);marker.title=timestamp(check.checked_at)+" UTC · "+(names[check.status]||check.status);marker.setAttribute("aria-label",marker.title);strip.append(marker);}
  $("chart-empty").hidden=history.some(c=>c.latency_ms!=null);
  drawChart();
}
function drawChart(){
  const canvas=$("chart"),bounds=canvas.getBoundingClientRect(),w=bounds.width,h=bounds.height;if(!w||!h)return;
  const ctx=canvas.getContext("2d"),dpr=window.devicePixelRatio||1;canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);ctx.scale(dpr,dpr);
  const history=state.history.slice(0,60).reverse();const valid=history.filter(c=>c.latency_ms!=null);
  if(!valid.length)return;
  const max=Math.max(10,...valid.map(c=>c.latency_ms)),step=Math.max(5,Math.ceil(max/4/5)*5),maximum=step*Math.ceil(max/step);
  const left=51,right=14,top=10,bottom=30,base=h-bottom,gh=h-top-bottom;
  ctx.font="10px system-ui,sans-serif";ctx.strokeStyle="#e4ebef";ctx.fillStyle="#778e9c";ctx.lineWidth=1;
  for(let v=0;v<=maximum;v+=step){const y=base-v/maximum*gh;ctx.textAlign="right";ctx.textBaseline="middle";ctx.fillText(v+" ms",left-6,y);ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(w-right,y);ctx.stroke();}
  const slot=(w-left-right)/Math.max(1,history.length),bw=Math.max(2,Math.min(25,slot*.65));
  history.forEach((c,i)=>{if(c.latency_ms==null)return;const bh=Math.max(1,c.latency_ms/maximum*gh);ctx.fillStyle=colors[c.status]||"#b6c5cd";ctx.fillRect(left+slot*(i+.5)-bw/2,base-bh,bw,bh);});
  const n=Math.min(history.length,w<440?3:5);ctx.fillStyle="#778e9c";ctx.textAlign="center";ctx.textBaseline="top";
  for(let i=0;i<n;i++){const idx=n===1?0:Math.round(i*(history.length-1)/(n-1));const t=timestamp(history[idx].checked_at);const x=Math.max(left+10,Math.min(w-31,left+slot*(idx+.5)));ctx.fillText(t.slice(11,19),x,base+8);}
}
async function refreshHistory(force=false){
  const selected=state.selected;if(!selected){state.history=[];state.historySignature=null;return;}
  const requestId=++state.historyId;
  try{
    const result=await request("/api/history?id="+encodeURIComponent(selected)+"&limit=120");
    if(requestId!==state.historyId||selected!==state.selected)return;
    const signature=JSON.stringify(result.checks);
    if(force||signature!==state.historySignature){state.history=result.checks;state.historySignature=signature;renderHistory();}
  }catch(err){if(selected===state.selected){notice(err.message,true);}}
}
function selectMonitor(id){if(state.selected!==id){state.selected=id;state.history=[];state.historySignature=null;renderMonitors();renderDetail();renderHistory();refreshHistory(true);}}
async function refresh(force=false){
  if(state.loading)return;
  state.loading=true;
  try{
    const s=await request("/api/state");
    $("connection").classList.remove("error");$("connection").replaceChildren(el("span","live-dot"),document.createTextNode(" Connected locally"));
    if(!s.monitors.some(m=>m.id===state.selected)){state.selected=s.monitors[0]?.id||null;state.history=[];state.historySignature=null;state.historyId++;force=true;}
    const signature=JSON.stringify([s.monitors,s.summary,s.running_checks]);state.snapshot=s;
    if(force||signature!==state.signature){state.signature=signature;renderMetrics();renderMonitors();renderDetail();}
    if(state.selected)await refreshHistory();
  }catch(err){$("connection").classList.add("error");$("connection").replaceChildren(el("span","live-dot"),document.createTextNode(" Disconnected"));notice("Cannot reach the local monitoring service.",true);}
  finally{state.loading=false;}
}
function openForm(m=null){
  state.editing=m?.id||null;$("form-title").textContent=m?"Edit monitor":"Add a monitor";$("form-error").textContent="";
  const v=m||{name:"",url:"",interval_seconds:60,timeout_seconds:5,expected_min:200,expected_max:299,slow_ms:1500,tls_warn_days:30};
  for(const [id,key] of [["monitor-name","name"],["monitor-url","url"],["monitor-interval","interval_seconds"],["monitor-timeout","timeout_seconds"],["monitor-min","expected_min"],["monitor-max","expected_max"],["monitor-slow","slow_ms"],["monitor-tls","tls_warn_days"]])$(id).value=v[key];
  $("edit-warning").hidden=!m;$("monitor-dialog").showModal();
}
function readForm(){return {name:$("monitor-name").value,url:$("monitor-url").value,interval_seconds:Number($("monitor-interval").value),timeout_seconds:Number($("monitor-timeout").value),expected_min:Number($("monitor-min").value),expected_max:Number($("monitor-max").value),slow_ms:Number($("monitor-slow").value),tls_warn_days:Number($("monitor-tls").value)};}
$("monitor-form").addEventListener("submit",async e=>{
  e.preventDefault();$("save-monitor").disabled=true;
  try{const config=readForm();const result=await (state.editing?request("/api/monitor/update",{id:state.editing,config}):request("/api/monitors",config));state.selected=result.id;state.history=[];state.historySignature=null;$("monitor-dialog").close();notice(state.editing?"Monitor updated.":"Monitor added. Automatic checks will start shortly.");await refresh(true);}
  catch(err){$("form-error").textContent=err.message;}
  finally{$("save-monitor").disabled=false;}
});
for(const id of ["add","add-top"])$(id).addEventListener("click",()=>openForm());
$("edit").addEventListener("click",()=>{if(latest())openForm(latest());});
$("close-dialog").addEventListener("click",()=>$("monitor-dialog").close());
$("cancel-dialog").addEventListener("click",()=>$("monitor-dialog").close());
$("demo").addEventListener("click",async()=>{
  $("demo").disabled=true;
  try{const data=await request("/api/demo",{});notice(data.created?"Added "+data.created+" local-only demo monitors.":"Local demo monitors already exist.");await refresh(true);}
  catch(err){notice(err.message,true);}finally{$("demo").disabled=false;}
});
$("search").addEventListener("input",renderMonitors);$("status-filter").addEventListener("change",renderMonitors);
$("refresh").addEventListener("click",()=>refresh(true));
$("check-now").addEventListener("click",async()=>{
  const m=latest();if(!m)return;$("check-now").disabled=true;
  try{await request("/api/monitor/check",{id:m.id});notice("Check requested for "+m.name+".");await refresh(true);}
  catch(err){notice(err.message,true);$("check-now").disabled=false;}
});
$("pause").addEventListener("click",async()=>{
  const m=latest();if(!m)return;$("pause").disabled=true;
  try{await request("/api/monitor/enabled",{id:m.id,enabled:!m.enabled});notice(m.enabled?"Automatic checks paused.":"Automatic checks resumed.");await refresh(true);}
  catch(err){notice(err.message,true);}finally{$("pause").disabled=false;}
});
$("delete").addEventListener("click",()=>{const m=latest();if(!m)return;state.deleting=m.id;$("delete-message").textContent=m.name;$("delete-dialog").showModal();});
$("cancel-delete").addEventListener("click",()=>$("delete-dialog").close());
$("confirm-delete").addEventListener("click",async()=>{
  if(!state.deleting)return;$("confirm-delete").disabled=true;
  try{await request("/api/monitor/delete",{id:state.deleting,confirm_delete:true});$("delete-dialog").close();state.deleting=null;notice("Monitor and local history deleted.");await refresh(true);}
  catch(err){$("delete-dialog").close();notice(err.message,true);}finally{$("confirm-delete").disabled=false;}
});
new ResizeObserver(drawChart).observe($("chart"));
renderMonitors();refresh(true);setInterval(()=>refresh(),4000);
