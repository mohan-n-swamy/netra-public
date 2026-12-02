/* Generated NetraReview layout with existing server-authoritative review controls. */
var config=JSON.parse(document.getElementById('review-config').textContent);
window.__root=config.root;
var cells=Array.from(document.querySelectorAll('.cell')), total=cells.length, marked={}, active=0;
var saved=false, saving=false, leaving=false;
var pips=document.querySelectorAll('#pips .pip');
function complete(cell,v){if(v==='PASS')return true;var s=cell.querySelector(v==='FAIL'?'.fail-reason':'.ca-reason');if(!s||!s.value)return false;if(v==='CANNOT_ASSESS'&&s.value==='ca_other'){var t=cell.querySelector('.ca-other').value;return t.trim().length>0&&t.length<=500;}return true;}
function refresh(){
  var n=Object.keys(marked).length;document.getElementById('nmarked').textContent=n;
  cells.forEach((c,i)=>{var k=c.dataset.key;pips[i].classList.toggle('done',!!marked[k]);c.classList.toggle('is-marked',!!marked[k]);});
  document.querySelectorAll('.check-group').forEach(g=>{var rows=Array.from(g.querySelectorAll('.cell'));g.querySelector('.group-count').textContent=rows.filter(c=>marked[c.dataset.key]).length+' of '+rows.length+' answered';});
  document.getElementById('submit').disabled=saved||saving||!config.review_ready||!total||n<total;
  document.getElementById('progressHint').textContent=saved?'Locked · read-only':!config.review_ready?'Waiting for both model evaluations. Reload when they finish.':n<total?'Answer each required check and choose a reason where needed.':'Ready to lock.';
}
function updateCell(cell,v){
  var fail=cell.querySelector('.fail-reason'),ca=cell.querySelector('.ca-reason'),other=cell.querySelector('.ca-other'),showOther=v==='CANNOT_ASSESS'&&ca.value==='ca_other';
  cell.querySelector('.ca-other-wrap').hidden=!showOther;other.required=showOther;if(!showOther)other.value='';
  if(complete(cell,v))marked[cell.dataset.key]={v:v,reason:v==='FAIL'?fail.value:v==='CANNOT_ASSESS'?ca.value:null,reason_text:showOther?other.value.trim():null};else delete marked[cell.dataset.key];
  var explanation=cell.querySelector('.cexp');explanation.classList.remove('none');
  explanation.textContent=v==='PASS'?(cell.dataset.key==='uploaded'?'Both required photos are recorded as uploaded.':'No defined defect is visible in the assessable evidence.'):v==='FAIL'?(fail.value?fail.selectedOptions[0].textContent:'Choose the fixed reason for this failure.'):(ca.value?ca.selectedOptions[0].textContent:'Evidence is insufficient. Select why this question cannot be assessed.');
  refresh();
}
cells.forEach(function(cell){
  var fail=cell.querySelector('.fail-reason'),ca=cell.querySelector('.ca-reason');
  cell.querySelectorAll('.seg button').forEach(function(b){b.onclick=function(){
    if(saved||saving)return;
    cell.querySelectorAll('.seg button').forEach(x=>{x.classList.remove('on');x.setAttribute('aria-pressed','false');});
    b.classList.add('on');b.setAttribute('aria-pressed','true');var v=b.dataset.v;
    cell.querySelector('.fail-reason-wrap').classList.toggle('open',v==='FAIL');cell.querySelector('.ca-reason-wrap').classList.toggle('open',v==='CANNOT_ASSESS');
    if(v==='FAIL'&&fail.options.length===2){fail.selectedIndex=1;fail.classList.remove('empty');}
    if(v!=='FAIL'){fail.value='';fail.classList.add('empty');}if(v!=='CANNOT_ASSESS'){ca.value='';ca.classList.add('empty');}
    updateCell(cell,v);
  };});
  [fail,ca].forEach(s=>s.onchange=function(){var selected=cell.querySelector('.seg button.on');s.classList.toggle('empty',!s.value);if(selected)updateCell(cell,selected.dataset.v);});
  cell.querySelector('.ca-other').oninput=function(){var selected=cell.querySelector('.seg button.on');if(selected)updateCell(cell,selected.dataset.v);};
});
function setActive(i,scroll=true){if(!total)return;active=Math.max(0,Math.min(total-1,i));cells.forEach((c,j)=>c.classList.toggle('is-focused',j===active));if(scroll)cells[active].scrollIntoView({block:'center'});}
setActive(0,false);refresh();
function nextUnanswered(){var i=cells.findIndex(c=>!marked[c.dataset.key]);if(i>=0){setActive(i);cells[i].querySelector('button').focus();}}
document.getElementById('nextUnanswered').onclick=nextUnanswered;
var confirmDialog=document.getElementById('confirm'),pendingAction=null;
function confirmAction(title,description,label,action){
  pendingAction=action;confirmDialog.replaceChildren();
  var h=document.createElement('h2');h.id='cfTitle';h.textContent=title;
  var p=document.createElement('p');p.className='note';p.textContent=description;
  var row=document.createElement('div');row.className='row';
  var stay=document.createElement('button');stay.type='button';stay.className='ui-btn ui-btn--secondary';stay.textContent='Keep reviewing';stay.onclick=()=>confirmDialog.close();
  var yes=document.createElement('button');yes.id='confirmAction';yes.type='button';yes.className='ui-btn ui-btn--primary';yes.textContent=label;yes.onclick=()=>{confirmDialog.close();pendingAction();};
  row.append(stay,yes);confirmDialog.append(h,p,row);confirmDialog.showModal();stay.focus();
}
function requestLock(){if(saved||saving||!config.review_ready||!total||Object.keys(marked).length!==total)return;confirmAction('Lock this review?','These '+total+' answers become read-only. '+(config.review_mode==='focused'?config.omitted_cell_count+' other checks remain not human-reviewed. ':'')+'Review saving and any penalty processing have separate statuses.','Lock review',submitCase);}
document.getElementById('submit').onclick=requestLock;
function dirty(){return !saved&&cells.some(c=>c.querySelector('.seg button.on'));}
window.addEventListener('beforeunload',e=>{if(dirty()&&!leaving){e.preventDefault();e.returnValue='';}});
document.addEventListener('click',e=>{var a=e.target.closest('a[href]');if(!a||e.defaultPrevented||e.button!==0||e.ctrlKey||e.metaKey||a.target==='_blank'||!dirty())return;e.preventDefault();confirmAction('Discard unsaved answers?','Your answers have not been locked. Leaving this case discards them.','Discard and leave',()=>{leaving=true;location.href=a.href;});});
var queue=document.getElementById('queue');document.getElementById('queueBtn').onclick=()=>queue.showModal();document.getElementById('qClose').onclick=()=>queue.close();
queue.addEventListener('click',e=>{var r=queue.getBoundingClientRect();if(e.target===queue&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))queue.close();});
document.addEventListener('keydown',function(e){
  if(!total||document.getElementById('lb').classList.contains('show')||document.querySelector('dialog[open]')||e.target.closest('input,select,textarea,button,a,[contenteditable=true],[role=dialog]'))return;
  if(e.key==='ArrowDown'){setActive(active+1);e.preventDefault();}else if(e.key==='ArrowUp'){setActive(active-1);e.preventDefault();}
  else if(['1','2','3'].includes(e.key)){cells[active].querySelectorAll('.seg button')[+e.key-1].click();if(active<total-1)setActive(active+1);}
  else if(e.key==='Enter')requestLock();
});
function submitCase(){
  if(saved||saving||!config.review_ready||!total||Object.keys(marked).length!==total)return;saving=true;refresh();
  var payload={};Object.keys(marked).forEach(k=>payload[k]={verdict:marked[k].v,reason:marked[k].reason||null,reason_text:marked[k].reason_text||null});
  var result=document.getElementById('save-result');
  fetch(config.root+'/api/review/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({review_item_id:config.review_item_id,cells:payload,rubric_version:config.rubric_version,request_fingerprint:config.request_fingerprint,review_scope_token:config.review_scope_token})})
  .then(async r=>{var j=await r.json();if(!r.ok||!j.ok)throw new Error(j.error||j.detail||'Review could not be saved');return j;})
  .then(j=>{
    saved=true;
    var messages={unmapped:'Penalty blocked: no approved Scheduler mapping for these reasons.',review_only:'Observation recorded. No penalty applies.',no_violations:'No confirmed penalty reasons.',preview:'Preview only. No review or penalty saved.',dry_run:'Penalty dry run only. No penalty written.',written:'Penalty write reported successful.',error:'Penalty write failed. Review remains saved.',skipped:'Penalty write skipped. Review remains saved.'};
    result.replaceChildren();result.hidden=false;
    var heading=document.createElement('p');heading.textContent=j.preview?'Preview complete':'Review saved and locked';result.append(heading);
    var status=document.createElement('p');status.textContent=messages[(j.penalty||{}).status]||'Penalty status unavailable. Review remains saved.';result.append(status);
    var next=document.createElement('a');next.href=config.queue_url||config.root+'/review';next.textContent='Return to review queue →';result.append(next);
    if(!j.preview){var archive=document.createElement('a');archive.href=config.root+'/archive/case/'+config.review_item_id;archive.textContent=' View locked results and comparison →';result.append(archive);}
    cells.forEach(c=>c.querySelectorAll('button,select,textarea').forEach(el=>el.disabled=true));document.getElementById('mStatus').textContent=j.preview?'Preview complete':'Locked';result.focus();
  }).catch(e=>{result.replaceChildren();result.hidden=false;var error=document.createElement('p');error.textContent='Review not saved. '+String(e.message);result.append(error);result.focus();})
  .finally(()=>{saving=false;refresh();});
}
