// 运行实际内联面板脚本，模拟延迟响应、扫码与本地退出，无网络访问。
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const page=fs.readFileSync("jlu_toolkit/ui_page.py","utf8");
const script=page.match(/\(function chaoxingPanel\(\)\{[\s\S]*?\n\}\)\(\);/)[0];
const controls=new Map();
function $(id){
 if(!controls.has(id))controls.set(id,{
  dataset:{},classList:{toggle(){}},setAttribute(){},removeAttribute(k){delete this[k]},
  addEventListener(k,f){this["on"+k]=f},showModal(){},close(){this.onclose()}
 });
 return controls.get(id);
}
const tabs=["work","exam","tasks","inbox"].map(cx=>({ ...$(cx),dataset:{cx} }));
$("#cx").querySelectorAll=()=>tabs;
let taskResult;
let ready=false, timer, resolveExam;
const refreshed=[];
async function api(path,body){
 switch(path.slice("/api/chaoxing/".length)){
  case "state":return {ready};
  case "start":return {flow:"abc"};
  case "poll":assert.equal(body.flow,"abc");ready=true;return {state:"ready"};
  case "refresh":
   refreshed.push(body.section);
   // fall through
  case "snapshot":{
   const reply=(items,warning="")=>({ready:true,data:{updated:1704067200,items,warning}});
   if(body.section==="work")return reply([{title:"<img>",course:"数学",pending:true},{title:"已提交",pending:false}]);
   if(body.section==="exam")return new Promise(resolve=>resolveExam=resolve);
   if(body.section==="tasks")return taskResult||reply([{title:"极限",course:"数学",count:3}],"物理");
   if(body.section==="inbox")return reply([{title:"通知",body:"<script>考场变更</script>",pending:true,status:"未读"}]);
   throw new Error(body.section);
  }
  case "logout":ready=false;return {};
  default:throw new Error(path);
 }
}
const context=vm.createContext({$,api,setTimeout:f=>{timer=f},clearTimeout:()=>{timer=null}});
vm.runInContext(page.split("\n").find(l=>l.startsWith("const $=s=>")).split(", esc=")[1].replace(/^/,"var esc="),context);
vm.runInContext(script,context);
(async()=>{
 assert.equal($("#cx-phone").hidden,true);
 await $("#cx-open").onclick();
 assert.equal($("#cx-login").hidden,false);
 await $("#cx-start").onclick();
 assert.equal($("#cx-img").src,"/api/chaoxing/qr/abc");
 await timer();
 const list=$("#cx-list");
 assert.match(list.innerHTML,/&lt;img&gt;/);
 assert.doesNotMatch(list.innerHTML,/<img>/);
 $("#cx-pending").checked=true;
 $("#cx-pending").onchange();
 assert.doesNotMatch(list.innerHTML,/已提交/);
 const late=tabs[1].onclick();
 await tabs[2].onclick();
 resolveExam({items:[{title:"过期请求"}]});await late;
 assert.match(list.innerHTML,/极限/);
 assert.doesNotMatch(list.innerHTML,/过期请求/);
 assert.match($("#cx-msg").textContent,/物理/);
 assert.match($("#cx-msg").textContent,/3 个任务点/);
 $("#cx-search").value="线性代数";$("#cx-search").oninput();
 assert.equal(list.innerHTML,"");
 const detail={course:"课<1>",reason:"进度缺失"};
 taskResult={ready:true,data:{updated:1704067200,items:[],warning:"37 门待核实",issues:[detail],note:"已核实 2/39 门课"}};
 await tabs[2].onclick();
 const msg=$("#cx-msg"), issues=$("#cx-issues");
 assert.match(msg.textContent,/未完成数量待核实/);
 assert.doesNotMatch(msg.textContent,/0 个任务点|课<1>/);
 assert.match(issues.innerHTML,/<details><summary>/);
 assert.match(issues.innerHTML,/课&lt;1&gt;/);
 taskResult.data.items=[{course:"历史",title:"旧课",count:6,cachedAt:1704067000},{course:"新",title:"新课",count:2}];
 await tabs[2].onclick();
 assert.match(msg.textContent,/已查到 2 个任务点/);
 assert.match(list.innerHTML,/历史记录/);
 taskResult.failure="未完整读取：课一、课二";
 taskResult.data.warning="未完整读取：课一、课三";
 await tabs[2].onclick();
 assert.doesNotMatch(msg.textContent,/未完整读取|课一/);
 assert.equal((issues.innerHTML.match(/课一/g)||[]).length,1);
 taskResult={ready:true,data:{updated:1704067200,items:[]}};
 await tabs[2].onclick();
 assert.match(msg.textContent,/未完成 0 个任务点/);
 assert.equal(issues.innerHTML,"");
 await tabs[3].onclick();
 assert.equal(issues.innerHTML,"");
 assert.match(list.innerHTML,/考场变更/);
 assert.doesNotMatch(list.innerHTML,/<script>/);
 assert.match($("#cx-stamp").textContent,/上次更新/);
 $("#cx-search").value="考场";$("#cx-search").oninput();
 assert.match(list.innerHTML,/通知/);
 assert.deepEqual(refreshed,[]);
 await $("#cx-refresh").onclick();
 assert.deepEqual(refreshed,["inbox"]);
 await $("#cx-logout").onclick();
 assert.equal(ready,false);assert.equal($("#cx-board").hidden,true);
 $("#cx-close").onclick();
 assert.equal($("#cx-msg").textContent,"");
 const nativeCalls=[];
 context.window={SuperJLU:{loginChaoxing(...args){nativeCalls.push(args)}}};
 vm.runInContext(script,context);
 await $("#cx-open").onclick();
 assert.equal($("#cx-phone").hidden,false);
 $("#cx-remember").checked=true;
 $("#cx-phone").onclick();
 assert.deepEqual(nativeCalls,[[true]]);
 await $("#cx").onlearningClosed({detail:false});
 assert.match($("#cx-msg").textContent,/WebView/);
 assert.equal($("#cx-start").disabled,false);
 $("#cx-phone").onclick();
 await $("#cx").onlearningClosed({detail:true});
 assert.match($("#cx-msg").textContent,/取消/);
 $("#cx-phone").onclick();
 ready=true;
 await $("#cx").onlearningClosed({detail:true});
 assert.equal($("#cx-board").hidden,false);
 assert.match(list.innerHTML,/数学/);
 await $("#cx-logout").onclick();
 assert.equal(ready,false);
 console.log("js_chaoxing_test: ok");
})().catch(e=>{console.error(e);process.exitCode=1});
