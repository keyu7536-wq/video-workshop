'use strict';
// Drafts stay in this browser and never include model credentials or media bytes.
const draftPrefix='video-workshop-draft-v1:';
const draftPageId=crypto.randomUUID();
const draftResumeNavigation=['reload','back_forward'].includes(performance.getEntriesByType('navigation')[0]?.type);
let previousDraftPage='';
try{previousDraftPage=sessionStorage.getItem(draftPrefix+'page')||'';}catch(_){}
let editorDraftBase=null,editorDraftBaseOptions=null,editorDraftJob=null,draftPaused=true,draftWriteError='',draftOtherRecords=[],draftMemory=null;
let newDraftKey=draftPrefix+'new:'+draftPageId,missingDraftAttachments=[];
function stableDraftJSON(value){
  if(Array.isArray(value))return '['+value.map(stableDraftJSON).join(',')+']';
  if(value&&typeof value==='object')return '{'+Object.keys(value).sort().filter(key=>value[key]!==undefined).map(key=>JSON.stringify(key)+':'+stableDraftJSON(value[key])).join(',')+'}';
  return JSON.stringify(value);
}
function editorDraftBody(job=state.job){return {plan:job.plan,brief:$('editorBrief').value,content_type:$('contentType').value,story_framework:$('storyFramework').value,...durationSettings()};}
function serverDraftBody(job){const r=job.request||{};return {plan:job.plan,brief:r.brief||'',content_type:r.content_type||'auto',story_framework:r.story_framework||'auto',duration_mode:r.duration_mode||'target',seconds:Number(r.seconds??100)};}
function serverDraftRevision(job){return job.editor_revision||stableDraftJSON(serverDraftBody(job));}
function editorDraftOptions(){return {display:displaySettings(),speech:speechSettings(),auto_repair:$('autoRepair').checked,final_review:$('finalReview').checked};}
function normalizedDraftOptions(options){
  const speech=options.speech||{},voice=speech.voice??appDefaults.default_voice,rate=speech.rate??appDefaults.default_rate;
  return {display:effectiveDisplaySettings(options.display||{}),speech:voice.startsWith('qwen:')?{voice}:{voice,rate,...(rate==='auto'?{adaptive_base_rate:speech.adaptive_base_rate||'+40%'}:{})},auto_repair:options.auto_repair??false,final_review:options.final_review??true};
}
function serverDraftOptions(job){const request=job.request||{},saved=storedSettings();return normalizedDraftOptions({display:request,speech:{...request,rate:request.rate??saved.rate??appDefaults.default_rate,adaptive_base_rate:request.adaptive_base_rate??saved.adaptive_base_rate??'+40%'},auto_repair:request.auto_repair,final_review:request.final_review});}
function sameDraftOptions(left,right){return stableDraftJSON(normalizedDraftOptions(left||{}))===stableDraftJSON(normalizedDraftOptions(right||{}));}
function editorOptionsChanged(){return state.job?.plan&&editorDraftBaseOptions&&!sameDraftOptions(editorDraftOptions(),editorDraftBaseOptions);}
function safeDraftPlan(plan){return plan&&typeof plan==='object'&&!Array.isArray(plan)&&typeof plan.title==='string'&&
  (!plan.source_issues||Array.isArray(plan.source_issues))&&(!plan.story?.steps||(Array.isArray(plan.story.steps)&&plan.story.steps.every(step=>step&&typeof step.block_id==='string')))&&
  Array.isArray(plan.blocks)&&plan.blocks.length>0&&plan.blocks.every(block=>block&&typeof block.id==='string'&&typeof block.chapter==='string'&&typeof block.narration==='string'&&
    Array.isArray(block.evidence)&&block.evidence.every(item=>item&&typeof item.quote==='string')&&Array.isArray(block.shots)&&block.shots.every(shot=>shot&&typeof shot.kind==='string'&&Array.isArray(shot.bbox)));}
function validDraft(record){return record&&record.version===1&&typeof record.key==='string'&&record.key.startsWith(draftPrefix)&&typeof record.job_id==='string'&&typeof record.page==='string'&&record.body&&typeof record.body==='object'&&record.options&&typeof record.options==='object'&&!Array.isArray(record.options)&&(record.job_id==='new'||safeDraftPlan(record.body.plan));}
function readDrafts(id){
  const rows=[];
  try{for(let i=0;i<localStorage.length;i++){const key=localStorage.key(i);if(!key?.startsWith(draftPrefix+id+':'))continue;try{const record=JSON.parse(localStorage.getItem(key));if(validDraft(record)&&record.key===key&&record.job_id===id)rows.push(record);}catch(_){}}}catch(_){draftWriteError='浏览器暂不能保存草稿，请先下载备份或复制文稿。';}
  return rows.sort((a,b)=>b.updated-a.updated);
}
function removeDraft(key){try{localStorage.removeItem(key);}catch(_){draftWriteError='浏览器草稿无法更新，请下载备份后再离开。';}}
function writeDraft(record,active=true){
  if(active&&draftMemory?.key===record.key&&draftMemory.base_revision===record.base_revision&&stableDraftJSON(draftMemory.body)===stableDraftJSON(record.body)&&stableDraftJSON(draftMemory.options)===stableDraftJSON(record.options))record.updated=draftMemory.updated;
  if(active)draftMemory=record;
  try{
    const previous=JSON.parse(localStorage.getItem(record.key)||'null');
    if(previous&&previous.base_revision===record.base_revision&&stableDraftJSON(previous.body)===stableDraftJSON(record.body)&&stableDraftJSON(previous.options)===stableDraftJSON(record.options)){if(active)draftWriteError='';return true;}
    localStorage.setItem(record.key,JSON.stringify(record));if(active)draftWriteError='';return true;
  }catch(_){if(active)draftWriteError='浏览器草稿未能保存，当前编辑仍在页面中。请下载备份或复制内容后再离开。';return false;}
}
function draftRecord(id,body,options){return {version:1,key:id==='new'?newDraftKey:draftPrefix+id+':'+draftPageId,job_id:id,page:draftPageId,base_revision:id==='new'?'new':editorDraftBase,base_options:editorDraftBaseOptions,updated:Date.now(),body:JSON.parse(JSON.stringify(body)),options:JSON.parse(JSON.stringify(options||{}))};}
function persistCurrentDraft(){
  if(draftPaused)return;
  if(state.job?.plan&&state.job.id===editorDraftJob){
    if(!state.dirty&&!durationSettingsChanged()&&!editorOptionsChanged()){renderDraftStatus();return;}
    writeDraft(draftRecord(state.job.id,editorDraftBody(),editorDraftOptions()));
  }else if(!state.job){
    const body={brief:$('brief').value,article:$('article').value,script:$('script').value,links:$('links').value,mode:state.mode,content_type:$('contentType').value,story_framework:$('storyFramework').value,...durationSettings(),attachments:[...new Set([...missingDraftAttachments,...state.uploads.map(file=>file.name)])]};
    if(!body.brief&&!body.article&&!body.script&&!body.links&&!body.attachments.length){removeDraft(newDraftKey);draftMemory=null;return;}
    writeDraft(draftRecord('new',body,{...editorDraftOptions(),auto_render:$('autoRender').checked,deep_read:$('deepRead').checked,web_research:$('webResearch').checked}));
  }
  renderDraftStatus();
}
function payloadContained(expected,actual){
  if(Array.isArray(expected))return Array.isArray(actual)&&expected.length===actual.length&&expected.every((value,index)=>payloadContained(value,actual[index]));
  if(expected&&typeof expected==='object')return actual&&typeof actual==='object'&&Object.keys(expected).every(key=>payloadContained(expected[key],actual[key]));
  return expected===actual;
}
function applyDraftOptions(options={}){
  if(options.display&&typeof options.display==='object')displayToForm(options.display);
  if(options.speech&&typeof options.speech==='object'){restoreSpeechSettings(options.speech);settingsToForm();}
  for(const [id,key] of [['autoRepair','auto_repair'],['finalReview','final_review'],['autoRender','auto_render'],['deepRead','deep_read'],['webResearch','web_research']])if(typeof options[key]==='boolean')$(id).checked=options[key];
}
function setDraftDuration(body){rememberedTargetSeconds=Number(body.seconds)||90;if(![...$('seconds').options].some(option=>Number(option.value)===rememberedTargetSeconds))$('seconds').add(new Option(`目标约 ${rememberedTargetSeconds} 秒`,rememberedTargetSeconds));$('seconds').value=body.duration_mode==='adaptive'?'auto':String(rememberedTargetSeconds);updateDurationHint();}
function applyEditorDraft(record){
  const bodyChanged=!payloadContained(record.body,serverDraftBody(state.job));
  state.job.plan=JSON.parse(JSON.stringify(record.body.plan));
  state.job.request={...state.job.request,brief:String(record.body.brief||'')};
  $('editorBrief').value=state.job.request.brief;$('brief').value=state.job.request.brief;
  $('contentType').value=record.body.content_type||'auto';$('storyFramework').value=record.body.story_framework||'auto';setDraftDuration(record.body);applyDraftOptions(record.options);state.dirty=bodyChanged;
}
function beginEditorDraft(job){
  draftPaused=true;editorDraftJob=job.id;editorDraftBase=serverDraftRevision(job);editorDraftBaseOptions=serverDraftOptions(job);draftMemory=null;draftWriteError='';
  let records=readDrafts(job.id);
  for(const record of records){if(payloadContained(record.body,serverDraftBody(job))&&sameDraftOptions(record.options,editorDraftBaseOptions)){removeDraft(record.key);}}
  records=readDrafts(job.id);
  const matching=records.filter(record=>record.base_revision===editorDraftBase&&sameDraftOptions(record.base_options,editorDraftBaseOptions));
  const own=matching.find(record=>record.page===draftPageId||(draftResumeNavigation&&record.page===previousDraftPage));
  const chosen=job.status==='processing'?null:own;
  draftOtherRecords=records.filter(record=>record!==chosen);
  if(chosen){applyEditorDraft(chosen);draftMemory=draftRecord(job.id,editorDraftBody(job),chosen.options);if(writeDraft(draftMemory)&&chosen.key!==draftMemory.key)removeDraft(chosen.key);}
  draftPaused=false;renderDraftStatus();return Boolean(chosen);
}
function beginDraftSave(body){persistCurrentDraft();return {job_id:state.job.id,key:draftPrefix+state.job.id+':'+draftPageId,body:JSON.parse(body),base_revision:editorDraftBase};}
function finishDraftSave(ticket,result){
  let record;
  try{record=JSON.parse(localStorage.getItem(ticket.key)||'null');}catch(_){}
  if(!record&&draftMemory?.key===ticket.key)record=draftMemory;
  const matches=record&&payloadContained(record.body,ticket.body)&&sameDraftOptions(record.options,record.base_options);
  if(matches)removeDraft(ticket.key);
  else if(validDraft(record)&&result.editor_revision){record.base_revision=result.editor_revision;record.updated=Date.now();writeDraft(record,state.job?.id===ticket.job_id);}
  if(state.job?.id===ticket.job_id){
    state.job.editor_revision=result.editor_revision||state.job.editor_revision;
    editorDraftBase=result.editor_revision||editorDraftBase;
    if(matches)draftMemory=null;
  }
}
function draftDownload(record){
  const text=record.job_id==='new'?['创作要求',record.body.brief,'文章',record.body.article,'文案',record.body.script,'链接',record.body.links].join('\n\n'):[record.body.plan.title,...record.body.plan.blocks.map(block=>block.narration)].join('\n\n');
  const blob=new Blob([text+'\n\n完整编辑记录（不含API密钥）\n'+JSON.stringify(record,null,2)],{type:'text/plain;charset=utf-8'});
  const url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download=`视频工坊-${record.job_id}-草稿.txt`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function renderDraftStatus(){
  const element=$('draftStatus'),input=$('inputDraftStatus');if(!element||!input)return;
  const isEditor=Boolean(state.job?.plan),target=isEditor?element:input;element.hidden=!isEditor;input.hidden=Boolean(state.job);
  const conflicts=draftOtherRecords.filter(record=>record.job_id===(isEditor?state.job.id:'new'));
  const memory=draftMemory?.job_id===(isEditor?state.job.id:'new')?draftMemory:null;
  const rows=[...(memory?[memory]:[]),...conflicts];
  if(!rows.length&&!draftWriteError){target.hidden=true;target.innerHTML='';target._draftMarkup='';return;}
  target.hidden=false;
  let message=draftWriteError||(memory?(isEditor?'浏览器草稿已保留，修改尚未提交。':'文字与设置已保存在当前浏览器。'):'找到此前保留的浏览器草稿。');
  if(conflicts.length)message+=' 服务端版本或编辑窗口已变化，旧草稿没有覆盖当前内容。';
  if(!isEditor&&missingDraftAttachments.length)message+=' 请重新添加附件：'+missingDraftAttachments.join('、')+'。';
  const markup=`<p>${escapeHTML(message)}</p>`+rows.map((record,index)=>`<div class="draft-actions"><small>${escapeHTML(new Date(record.updated).toLocaleString())}</small><button type="button" class="secondary" data-draft-download="${index}">下载草稿</button>${conflicts.includes(record)?`<button type="button" class="secondary" data-draft-restore="${index}" ${state.active||state.dirty?'disabled':''}>恢复到编辑器</button><button type="button" class="secondary" data-draft-discard="${index}">删除此备份</button>`:''}</div>`).join('');
  // A textarea's blur/change precedes the button click. Keep the same button
  // node for unchanged notices, otherwise that click loses its target.
  if(target._draftMarkup!==markup){target.innerHTML=markup;target._draftMarkup=markup;}
  target.querySelectorAll('[data-draft-download]').forEach(button=>button.onclick=()=>draftDownload(rows[Number(button.dataset.draftDownload)]));
  target.querySelectorAll('[data-draft-discard]').forEach(button=>button.onclick=()=>{const record=rows[Number(button.dataset.draftDiscard)];removeDraft(record.key);draftOtherRecords=draftOtherRecords.filter(item=>item.key!==record.key);renderDraftStatus();});
  target.querySelectorAll('[data-draft-restore]').forEach(button=>button.onclick=()=>{const record=rows[Number(button.dataset.draftRestore)];if(state.active||state.dirty)return;draftPaused=true;if(isEditor)applyEditorDraft(record);else applyInputDraft(record);draftOtherRecords=draftOtherRecords.filter(item=>item.key!==record.key);draftPaused=false;persistCurrentDraft();if(isEditor){renderEditor();renderOutput();updateControls();}renderDraftStatus();});
}
function applyInputDraft(record){
  const body=record.body;for(const id of ['brief','article','script','links'])$(id).value=String(body[id]||'');
  state.mode=body.mode==='script'?'script':'auto';document.querySelectorAll('[data-mode]').forEach(button=>button.classList.toggle('selected',button.dataset.mode===state.mode));$('autoText').hidden=state.mode!=='auto';$('scriptText').hidden=state.mode!=='script';
  $('contentType').value=body.content_type||'auto';$('storyFramework').value=body.story_framework||'auto';setDraftDuration(body);applyDraftOptions(record.options);missingDraftAttachments=Array.isArray(body.attachments)?body.attachments.filter(name=>typeof name==='string'):[];updateStoryHint();
}
function restoreInputDraft(){
  draftPaused=true;editorDraftJob=null;editorDraftBase=null;draftMemory=null;
  const records=readDrafts('new'),chosen=draftResumeNavigation?records.find(record=>record.page===previousDraftPage):null;draftOtherRecords=records.filter(record=>record!==chosen);
  if(chosen)applyInputDraft(chosen);draftPaused=false;
  if(chosen){persistCurrentDraft();if(!draftWriteError&&chosen.key!==newDraftKey)removeDraft(chosen.key);}renderDraftStatus();
}
function leavingDraftView(){persistCurrentDraft();draftPaused=true;}
function newDraftView(){editorDraftJob=null;editorDraftBase=null;draftMemory=null;missingDraftAttachments=[];newDraftKey=draftPrefix+'new:'+crypto.randomUUID();draftOtherRecords=readDrafts('new');draftPaused=false;renderDraftStatus();const url=new URL(location.href);url.searchParams.delete('job');history.replaceState(null,'',url);}
function editorDraftURL(id){const url=new URL(location.href);url.searchParams.set('job',id);history.replaceState(null,'',url);}
function submittedInputDraft(){persistCurrentDraft();return draftMemory?.job_id==='new'?JSON.parse(JSON.stringify(draftMemory)):null;}
function finishInputDraft(record){if(!record)return;try{const current=JSON.parse(localStorage.getItem(record.key)||'null');if(current&&stableDraftJSON(current.body)===stableDraftJSON(record.body))removeDraft(record.key);}catch(_){}draftMemory=null;}
function initializeDraftRecovery(){
  // Do not claim the previous page's drafts until all editor modules loaded.
  try{sessionStorage.setItem(draftPrefix+'page',draftPageId);}catch(_){}
  $('reviewBanner').insertAdjacentHTML('beforebegin','<section id="draftStatus" class="notice" role="status" hidden></section>');
  $('view-create').insertAdjacentHTML('afterbegin','<section id="inputDraftStatus" class="notice" role="status" hidden></section>');
  for(const event of ['input','change'])document.addEventListener(event,()=>queueMicrotask(persistCurrentDraft));
  window.addEventListener('pagehide',persistCurrentDraft);
  window.addEventListener('beforeunload',event=>{persistCurrentDraft();if(draftWriteError&&(state.dirty||draftMemory)){event.preventDefault();event.returnValue='';}});
}
