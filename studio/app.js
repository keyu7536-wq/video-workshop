'use strict';
const $ = id => document.getElementById(id);
const escapeHTML = text => String(text ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const state = {uploads:[], reuseFiles:[], mode:'auto', job:null, active:false, dirty:false, shot:null, crop:null, polling:false, saving:false, creating:false, rendering:false};
let jobLoadToken=0,uploadContext=0;
let rememberedTargetSeconds=90;
function durationSettings(){return {duration_mode:$('seconds').value==='auto'?'adaptive':'target',seconds:$('seconds').value==='auto'?rememberedTargetSeconds:Number($('seconds').value)};}
function durationSettingsChanged(){
  if(!state.job?.request)return false;
  const saved=state.job.request,current=durationSettings(),mode=saved.duration_mode||'target';
  return current.duration_mode!==mode||(mode==='target'&&current.seconds!==Number(saved.seconds??100));
}
function updateDurationHint(){
  $('durationHint').textContent=$('seconds').value==='auto'?'不设固定秒数，按实际配音和镜头确定片长。':'按目标时长写稿，实际片长以配音和镜头为准。';
}
function reviewNeedsChanges(review){return Boolean(review&&(review.ready===false||(review.issues||[]).some(issue=>issue.severity==='error')));}
function currentPlanBlocked(job=state.job){return Boolean(job?.plan&&job.status!=='failed'&&reviewNeedsChanges(job.review)&&!job.review.stale&&!(job===state.job&&(state.dirty||displaySettingsChanged()||durationSettingsChanged())));}
function repairBudgetExhausted(){const budget=state.job?.repair_budget;return Boolean(budget&&!budget.stale&&budget.remaining===0&&!budget.pending_review);}
function jobStatusLabel(job){return job.status==='review_needed'&&job.stage==='plan_review'?'分镜待修改':({completed:'已生成',review_needed:'待复核草稿',prepared:'分镜已准备',failed:'需要处理',processing:'制作中',created:'新任务',cancelled:'已停止'})[job.status]||job.status;}
let config = {backend:'codex', api_base:'https://api.openai.com/v1', model:'gpt-4.1', rate:'+50%', adaptive_base_rate:'+40%', key:''};
function storedSettings(){try{const saved=JSON.parse(localStorage.getItem('video-workshop-settings')||'{}');return saved&&typeof saved==='object'&&!Array.isArray(saved)?saved:{};}catch(_){return {};}}
{ const saved=storedSettings(); for (const key of ['backend','api_base','model','rate','adaptive_base_rate']) if(saved[key]) config[key]=saved[key]; }

async function api(path, options={}) {
  const response=await fetch(path,{...options,headers:{...(options.body?{'Content-Type':'application/json'}:{}),...options.headers}});
  const data=await response.json(); if(!response.ok) throw Error(data.error || '请求失败'); return data;
}
function toast(message) { $('toast').textContent=message; $('toast').hidden=false; clearTimeout(toast.timer); toast.timer=setTimeout(()=>$('toast').hidden=true,6000); }
function tab(name) { document.querySelectorAll('.view').forEach(view=>view.hidden=view.id!==`view-${name}`);$('quickCreate').hidden=name!=='create';document.querySelectorAll('[data-tab]').forEach(button=>{button.classList.toggle('active',button.dataset.tab===name);button.setAttribute('aria-selected',String(button.dataset.tab===name));}); }
document.querySelectorAll('[data-tab]').forEach(button=>button.addEventListener('click',()=>tab(button.dataset.tab)));
document.querySelectorAll('[data-close]').forEach(button=>button.addEventListener('click',()=>$(button.dataset.close).close()));
document.querySelectorAll('[data-mode]').forEach(button=>button.addEventListener('click',()=>{
  state.mode=button.dataset.mode; document.querySelectorAll('[data-mode]').forEach(b=>b.classList.toggle('selected',b===button));
  $('autoText').hidden=state.mode!=='auto';$('scriptText').hidden=state.mode!=='script';
  updateStoryHint();
}));

function updateStoryHint(){
  const order={auto:'根据资料安排讲解顺序。',problem_solution:'参考已有做法、问题、改进、方法和结果，可合并或调整顺序。',source_order:'按原文顺序讲解。'}[$('storyFramework').value];
  const scope=state.job?.plan?'当前已有文稿，保存和重新生成均保留原文。要按新结构重写，请新建任务。':state.mode==='script'?'已有文案按原文保留，结构选项只供配镜头参考。':$('article').value.trim()?'正文用作写稿参考。需要逐字保留，请选择“使用我的文案”。':'只使用资料支持的内容。';
  $('storyFrameworkHint').textContent=order+' '+scope;
}
for(const id of ['contentType','storyFramework'])$(id).onchange=()=>{if(state.job?.plan){state.dirty=true;renderPlanReview();updateControls();}updateStoryHint();};
$('article').addEventListener('input',updateStoryHint);

function syncSpeechControls(){
  const local=$('voice').value.startsWith('qwen:');
  for(const id of ['rate','speechRate']){$(id).value=config.rate;$(id).disabled=local;}
  if($('adaptiveBaseRate')){$('adaptiveBaseRate').value=config.adaptive_base_rate||'+40%';$('adaptiveBaseWrap').hidden=local||config.rate!=='auto';}
  $('speechRateHint').textContent=local?'本地 Qwen 使用独立配音设置，不使用百分比语速。切回 Edge 后恢复所选语速。':'修改语速后需重新生成，已有视频的声音不变。';
}
function persistSettings(){const {key,...publicSettings}=config;localStorage.setItem('video-workshop-settings',JSON.stringify({...publicSettings,workflow_version:1}));}
function restoreSpeechSettings(request={}){
  const saved=storedSettings();
  $('voice').value=request.voice??appDefaults.default_voice;
  config.rate=request.rate??saved.rate??appDefaults.default_rate;
  config.adaptive_base_rate=request.adaptive_base_rate??saved.adaptive_base_rate??'+40%';
}
function settingsToForm() { $('backend').value=config.backend;$('apiBase').value=config.api_base;$('model').value=config.model;$('apiKey').value=config.key;syncSpeechControls();$('apiFields').hidden=config.backend!=='api'; }
function settingsFromForm() { return {backend:$('backend').value,api_base:$('apiBase').value.trim(),model:$('model').value.trim(),key:$('apiKey').value.trim(),rate:$('rate').value,adaptive_base_rate:config.adaptive_base_rate||'+40%'}; }
function backendLabel() { $('backendLabel').textContent=config.backend==='api'?`API · ${config.model}`:'Codex CLI'; }
function modelSettings(){return {backend:config.backend,api_base:config.api_base,model:config.model,key:config.key};}
function speechSettings(){return {voice:$('voice').value,rate:config.rate,...(config.rate==='auto'&&!$('voice').value.startsWith('qwen:')?{adaptive_base_rate:config.adaptive_base_rate}: {})};}
$('openSettings').onclick=()=>{settingsToForm();$('settingsDialog').showModal();};
$('backend').onchange=()=>{$('apiFields').hidden=$('backend').value!=='api';};
$('settingsForm').onsubmit=event=>{event.preventDefault();config=settingsFromForm();persistSettings();settingsToForm();backendLabel();renderOutput();$('settingsDialog').close();toast('设置已更新，后续制作会自动调用所选 AI。');};
for(const id of ['rate','speechRate'])$(id).onchange=()=>{config.rate=$(id).value;syncSpeechControls();persistSettings();renderOutput();};
$('voice').onchange=()=>{syncSpeechControls();renderOutput();};
$('seconds').onchange=()=>{if($('seconds').value!=='auto')rememberedTargetSeconds=Number($('seconds').value);updateDurationHint();if(state.job?.plan){renderPlanReview();updateControls();}};
$('testApi').onclick=async()=>{const button=$('testApi');button.disabled=true;$('apiTestMessage').textContent='正在测试图片输入与 JSON 输出…';try{const result=await api('/api/test-api',{method:'POST',body:JSON.stringify(settingsFromForm())});$('apiTestMessage').textContent=result.message;}catch(error){$('apiTestMessage').textContent=error.message;}finally{button.disabled=false;}};
backendLabel();

function releaseUpload(record){if(record?.previewURL){URL.revokeObjectURL(record.previewURL);record.previewURL=null;}}
function clearUploads(){++uploadContext;state.uploads.forEach(releaseUpload);state.uploads=[];}
function renderUploads() {
  refreshPreviewSources();
  const retained=state.reuseFiles.map(index=>{const file=state.job.request.files[index];return `<div class="file-chip"><span>${escapeHTML(file.name)}</span><small>复用原附件</small><button type="button" data-unreuse="${index}" aria-label="不复用${escapeHTML(file.name)}">×</button></div>`;}).join('');
  $('attachments').innerHTML=retained+state.uploads.map((file,index)=>`<div class="file-chip"><span>${escapeHTML(file.name)}</span><small>${file.loading?'上传中…':(file.size/1024/1024).toFixed(1)+' MB'}</small><button type="button" data-remove="${index}" aria-label="移除${escapeHTML(file.name)}">×</button></div>`).join('');
  $('attachments').querySelectorAll('[data-remove]').forEach(button=>button.onclick=()=>{state.uploads.splice(Number(button.dataset.remove),1).forEach(releaseUpload);renderUploads();});
  $('attachments').querySelectorAll('[data-unreuse]').forEach(button=>button.onclick=()=>{state.reuseFiles=state.reuseFiles.filter(index=>index!==Number(button.dataset.unreuse));renderUploads();});
}
async function addFiles(files) {
  const context=uploadContext;
  // FileList is live: clearing the chooser after this first await empties it.
  for (const file of Array.from(files)) {
    if(context!==uploadContext)return;
    const record={name:file.name,size:file.size,loading:true,previewURL:/^(image|video)\//.test(file.type)?URL.createObjectURL(file):null,previewType:file.type};state.uploads.push(record);renderUploads();
    try { const response=await fetch('/api/upload',{method:'POST',headers:{'X-Filename':encodeURIComponent(file.name),'Content-Type':'application/octet-stream'},body:file});const data=await response.json();if(!response.ok)throw Error(data.error);Object.assign(record,data,{loading:false}); }
    catch(error){releaseUpload(record);if(context!==uploadContext)return;state.uploads=state.uploads.filter(item=>item!==record);toast(error.message);}
    if(context!==uploadContext)return;
    renderUploads();
  }
}
$('dropzone').onclick=()=>$('fileInput').click();$('dropzone').onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();$('fileInput').click();}};
$('fileInput').onchange=event=>{addFiles(event.target.files);event.target.value='';};
$('dropzone').ondragover=event=>{event.preventDefault();$('dropzone').classList.add('drag');};$('dropzone').ondragleave=()=>$('dropzone').classList.remove('drag');$('dropzone').ondrop=event=>{event.preventDefault();$('dropzone').classList.remove('drag');addFiles(event.dataTransfer.files);};

let listedJobs=[];
function renderJobs(){
  const query=($('jobSearch')?.value||'').trim().toLocaleLowerCase();
  const visible=listedJobs.filter(job=>!query||String(job.title||'').toLocaleLowerCase().includes(query));
  $('jobList').innerHTML=visible.length?visible.map(job=>`<button class="job-button ${state.job?.id===job.id?'selected':''}" data-job="${escapeHTML(job.id)}">${escapeHTML(job.title)}<small>${escapeHTML(jobStatusLabel(job))}</small></button>`).join(''):`<p class="small muted">${query?'没有匹配的作品，试试其他关键词。':'你的创作会显示在这里。'}</p>`;
  $('jobList').querySelectorAll('[data-job]').forEach(button=>button.onclick=()=>loadJob(button.dataset.job));
}
async function refreshJobs() { try { const result=await api('/api/jobs');listedJobs=result.jobs;renderJobs(); } catch(error){toast(error.message);} }
$('jobSearch')?.addEventListener('input',renderJobs);
$('refreshJobs').onclick=refreshJobs;
$('newProject').onclick=()=>{if(state.active)return toast('请等待当前制作完成，或先停止任务。');leavingDraftView();++jobLoadToken;state.job=null;state.dirty=false;restoreInputs();$('contentType').value='auto';$('storyFramework').value='auto';updateStoryHint();$('voice').value=appDefaults.default_voice;const saved=storedSettings();config.rate=saved.rate||appDefaults.default_rate;config.adaptive_base_rate=saved.adaptive_base_rate||'+40%';settingsToForm();displayToForm({layout_style:'immersive',show_sources:false,show_disclosure:false,minimal_text:true});renderUploads();$('projectName').textContent='新的视频';$('taskStatus').hidden=true;$('researchPanel').innerHTML='';$('reviewBanner').innerHTML='';$('storyboard').innerHTML='';$('finalReviewPanel').innerHTML='';$('downloadLinks').innerHTML='';$('videoPlayer').pause();$('videoPlayer').removeAttribute('src');$('videoPlayer').hidden=true;$('videoEmpty').hidden=false;setPlaybackAudioJob(null);renderMeasuredSegments(false);newDraftView();updateControls();tab('create');refreshJobs();};

function updateControls() { const editable=Boolean(state.job?.plan),blocked=currentPlanBlocked(),recovery=blocked?null:state.job?.recovery;$('retryJob').hidden=!recovery;$('retryJob').disabled=state.active;$('retryJob').textContent=recovery?.label||'继续制作';$('retryReview').hidden=recovery?.action!=='review';$('retryReview').disabled=state.active;$('regenerateDisplay').hidden=!editable;$('regenerateDisplay').disabled=state.active||blocked;$('createButton').disabled=state.active||state.creating;$('quickCreate').disabled=state.active||state.creating;$('savePlan').disabled=!editable||state.active||state.saving||state.rendering;$('renderButton').disabled=!editable||state.active||state.saving||state.rendering||blocked;$('renderButton').title=blocked?'请先修改下方指出的问题，或选择自动修正并生成。':'';$('replan').disabled=!editable||state.active;$('editInputs').hidden=!state.job;$('editInputs').disabled=state.active;$('exportButton').disabled=blocked||state.dirty||state.active||!(state.job?.can_export??['completed','review_needed'].includes(state.job?.status));if($('repairPlanButton'))$('repairPlanButton').disabled=state.active||repairBudgetExhausted();persistCurrentDraft(); }
$('quickCreate').onclick=()=>$('createButton').click();
async function createVideo(){
  if(state.uploads.some(file=>file.loading))return toast('请等待附件上传完成。');
  try{validateDisplayForm();await requireDisplayServer();}catch(error){return toast(error.message);}
  const body={...config,content_type:$('contentType').value,story_framework:$('storyFramework').value,brief:$('brief').value.trim(),article:$('article').value.trim(),script:state.mode==='script'?$('script').value.trim():'',
    uploads:state.uploads.map(file=>file.id),from_job:state.job?.id,reuse_files:state.reuseFiles,links:$('links').value.split(/\n/).map(value=>value.trim()).filter(Boolean),...durationSettings(),
    ...displaySettings(),voice:$('voice').value,auto_render:$('autoRender').checked,web_research:$('webResearch').checked,deep_read:$('deepRead').checked,final_review:$('finalReview').checked,auto_repair:$('autoRepair').checked,export_formats:['mp4','wav','vtt']};
  if(!body.uploads.length&&!body.reuse_files.length&&!body.links.length&&!body.article&&!body.script)return toast('请先粘贴文案、文章或添加资料。');
  if(state.mode==='script'&&!body.script)return toast('请填写你希望保留的文案。');
  const submittedDraft=submittedInputDraft();
  try{state.active=true;updateControls();const result=await api('/api/create',{method:'POST',body:JSON.stringify(body)});finishInputDraft(submittedDraft);state.job={id:result.job_id};editorDraftURL(result.job_id);state.reuseFiles=[];renderUploads();$('taskStatus').hidden=false;toast('任务已开始，AI 正在读取资料。');await poll();}catch(error){state.active=false;updateControls();toast(error.message);}
}
$('createButton').onclick=async()=>{if(state.creating||state.active)return;state.creating=true;updateControls();try{await createVideo();}finally{state.creating=false;updateControls();}};

async function loadJob(id) {
  if(state.dirty&&!confirm('当前修改尚未提交，将保留为浏览器草稿。是否打开另一个任务？'))return;
  persistCurrentDraft();
  const token=++jobLoadToken;
  try{const job=await api('/api/job?id='+encodeURIComponent(id));if(token!==jobLoadToken)return;draftPaused=true;state.job=job;state.dirty=false;restoreInputs(state.job.request||{});$('contentType').value=state.job.request?.content_type||'auto';$('storyFramework').value=state.job.request?.story_framework||'auto';updateStoryHint();displayToForm(state.job.request||{});restoreSpeechSettings(state.job.request);const savedModel=state.job.request||{};if(savedModel.api_base&&savedModel.api_base!==config.api_base)config.key='';for(const key of ['backend','api_base','model'])if(savedModel[key])config[key]=savedModel[key];settingsToForm();backendLabel();refreshPreviewSources();$('projectName').textContent=state.job.plan?.title||state.job.legacy_plan?.title||'视频任务';renderEditor();if(job.plan)beginEditorDraft(job);else{draftPaused=false;draftMemory=null;draftOtherRecords=[];renderDraftStatus();}renderEditor();editorDraftURL(job.id);renderOutput();updateControls();refreshJobs();tab(state.dirty||state.job.stage==='plan_review'||currentPlanBlocked()?'editor':['completed','review_needed'].includes(state.job.status)?'output':'editor');}catch(error){draftPaused=false;toast(error.message);}
}
function sourceURL(sourceId) { return `/api/source?job=${encodeURIComponent(state.job.id)}&id=${encodeURIComponent(sourceId)}`; }
function reviewIssueHTML(issue){
  const blocks=state.job.plan.blocks,bi=blocks.findIndex(block=>block.id===issue.block_id),block=blocks[bi];
  const title=block?`第 ${bi+1} 段 · ${block.chapter||block.id}`:'整体计划';
  const action=block?(block.shots.length===1?`<button type="button" class="secondary" data-review-shot="${bi},0">调整此镜头</button>`:`<button type="button" class="secondary" data-review-block="${bi}">定位此段</button>`):'';
  return `<li><div class="review-issue-heading"><strong>${escapeHTML(title)}</strong>${action}</div><p>${escapeHTML(issue.reason)}</p></li>`;
}
function renderPlanReview(){
  const job=state.job,plan=job?.plan,review=job?.review,blocked=currentPlanBlocked();
  const displayChanged=displaySettingsChanged(),durationChanged=durationSettingsChanged(),pending=Boolean(plan&&(state.dirty||review?.stale||displayChanged||durationChanged));
  const failure=job?.status==='failed'&&!blocked?(job.error||'本次生成未完成，请查看制作日志。'):'';
  const failureHTML=failure?`<div class="notice error" role="alert"><strong>本次生成未完成</strong><div class="review-reason">${escapeHTML(failure)}</div></div>`:'';
  if(!plan){$('reviewBanner').innerHTML=failureHTML;return;}
  const errors=(review?.issues||[]).filter(issue=>issue.severity==='error'),warnings=(review?.issues||[]).filter(issue=>issue.severity!=='error');
  let html=failureHTML;
  if(displayChanged)html+='<div class="notice warning"><strong>画面设置待复核</strong><p>画面设置生成时才提交。点击“复核并生成视频”或“用当前画面与配音设置重新生成”，程序会按新画幅与布局重新检查；“保存修改”只保存文稿和镜头。下方为上次复核意见。</p></div>';
  if(durationChanged)html+='<div class="notice warning"><strong>时长设置待复核</strong><p>保存后按新时长设置复核。切换时长选项不会直接改写当前文稿，实际片长仍随配音和镜头确定。</p></div>';
  if(pending&&(state.dirty||review?.stale))html+='<div class="notice warning"><strong>修改尚未复核</strong><p>保存后点击“复核并生成视频”，程序会按当前文稿和镜头重新检查。下方为上次复核意见。</p></div>';
  if(blocked){
    html+=`<section class="notice error plan-review-blocked" role="alert"><strong>分镜待修改 · ${errors.length||1} 项需要修改</strong><p>内容复核尚未通过，已保留文稿与分镜。请修改对应段落或镜头，再复核生成。</p>`;
    html+=errors.length?`<ul class="review-issues">${errors.map(reviewIssueHTML).join('')}</ul>`:`<p>${escapeHTML(review?.summary||'审核没有返回具体问题，请查看制作日志。')}</p>`;
    html+='<div class="review-repair-actions"><button type="button" id="repairPlanButton" class="primary">自动修正并生成</button><p class="small">全流程最多 3 次自动返修，重新复核通过后才生成。可能调整文稿与镜头；已有保护文稿仍按原文保留。</p></div></section>';
  }else if(errors.length){html+=`<details class="notice warning"><summary>上次复核 · ${errors.length} 项修改意见</summary><ul class="review-issues">${errors.map(reviewIssueHTML).join('')}</ul></details>`;}
  else if(!pending&&review?.ready===true){html+='<div class="notice">资料与文稿已完成自动复核。你仍可在下方修改，导出前会再次检查更改。</div>';}
  else if(!pending&&!review){html+='<div class="notice">文稿与分镜已生成，尚无内容复核结果。</div>';}
  if(warnings.length)html+=`<details class="notice warning"><summary>${warnings.length} 条非阻断提示</summary><ul class="review-issues">${warnings.map(reviewIssueHTML).join('')}</ul></details>`;
  if(plan.source_issues?.length)html+=`<details class="notice"><summary>${plan.source_issues.length} 条来源说明</summary><ul class="review-issues">${plan.source_issues.map(note=>`<li>${escapeHTML(note)}</li>`).join('')}</ul></details>`;
  if(job.repair_budget){
    const budget=job.repair_budget;
    html+=budget.error?`<p id="repairBudgetStatus" class="small notice warning">无法读取自动返修次数：${escapeHTML(budget.error)}</p>`:`<p id="repairBudgetStatus" class="small muted">自动返修：已用 ${escapeHTML(budget.used)} / ${escapeHTML(budget.limit??3)} 次，剩余 ${escapeHTML(budget.remaining)} 次。${budget.pending_review?'已有候选等待复核；继续时只复核同一候选，不再次改写。':budget.stale?'输入已修改，生成时会核对新的返修预算。':repairBudgetExhausted()?'本版自动返修已用完，请根据意见手动修改；反复点击不会重置次数。':''}</p>`;
  }
  $('reviewBanner').innerHTML=html+visualQualityHTML();
  $('reviewBanner').querySelectorAll('[data-review-shot]').forEach(button=>button.onclick=()=>openShot(...button.dataset.reviewShot.split(',').map(Number)));
  $('reviewBanner').querySelectorAll('[data-review-block]').forEach(button=>button.onclick=()=>{
    const card=$('storyboard').querySelector(`[data-block-index="${button.dataset.reviewBlock}"]`);
    if(card){card.scrollIntoView({behavior:'smooth',block:'center'});card.querySelector('[data-narration]').focus({preventScroll:true});}
  });
  if($('repairPlanButton'))$('repairPlanButton').onclick=async()=>{
    if(state.active||!currentPlanBlocked()||repairBudgetExhausted())return;
    $('autoRepair').checked=true;
    await $('renderButton').onclick();
  };
}
function renderEditor() {
  const job=state.job, plan=job?.plan;
  $('editorBriefWrap').hidden=!plan;$('editorBrief').value=job?.request?.brief||'';
  const failure=job?.status==='failed'?(job.error||'本次生成未完成，请查看制作日志。'):'';
  renderPlanReview();
  renderStoryline();
  if(!plan){$('editorSummary').textContent=failure?'文稿与分镜尚未生成，请根据下方具体错误处理。':job?.legacy_plan?'这是旧版任务，可在“预览与导出”播放；新建任务后支持可视化编辑。':'先添加资料，AI 会生成文稿与分镜。';$('storyboard').innerHTML='';return;}
  const characters=plan.blocks.reduce((n,block)=>n+block.narration.length,0);
  $('editorSummary').textContent=`${plan.blocks.length} 段 · ${characters} 字`;
  $('storyboard').innerHTML=plan.blocks.map((block,bi)=>`<article class="story-card" data-block-index="${bi}"><div class="block-index">${String(bi+1).padStart(2,'0')}</div><div><div class="block-heading"><input aria-label="第${bi+1}段章节" data-chapter="${bi}" maxlength="20" value="${escapeHTML(block.chapter)}"></div><textarea aria-label="第${bi+1}段文稿" data-narration="${bi}" rows="4">${escapeHTML(block.narration)}</textarea><div class="evidence-note">${block.evidence.length?`${block.evidence.length} 条原文依据 · ${block.evidence.map(item=>escapeHTML(item.quote.slice(0,38))+'…').join(' / ')}`:'文案／画面讲解，暂无逐句文字依据'}</div></div><div class="shot-list">${block.shots.map((shot,si)=>`<button class="shot-mini" data-shot="${bi},${si}">${['page','image'].includes(shot.kind)?`<img src="${sourceURL(shot.source_id)}" alt="素材预览" loading="lazy">`:'<span style="font-size:23px;padding:0 9px">'+(shot.kind==='video'?'▷':'▤')+'</span>'}<span>${escapeHTML(shot.label||'讲解画面')}<small>${({page:'PDF 原图',image:'提供的图片',video:'原视频',card:'讲解卡片',diagram:'旁白驱动动态图'})[shot.kind]} · ${escapeHTML(plannedShotTiming(shot))}${shot.cue?' · 读到“'+escapeHTML(shot.cue)+'”切入':''}</small></span></button>`).join('')}</div></article>`).join('');
  $('storyboard').querySelectorAll('[data-narration]').forEach(input=>input.oninput=()=>{plan.blocks[Number(input.dataset.narration)].narration=input.value;state.dirty=true;renderPlanReview();updateControls();renderMeasuredSegments(false);});
  $('storyboard').querySelectorAll('[data-chapter]').forEach(input=>input.oninput=()=>{plan.blocks[Number(input.dataset.chapter)].chapter=input.value;state.dirty=true;renderPlanReview();updateControls();renderMeasuredSegments(false);});
  $('storyboard').querySelectorAll('[data-shot]').forEach(button=>button.onclick=()=>openShot(...button.dataset.shot.split(',').map(Number)));
  renderDirectorFields();
  renderStoryline();
}
async function savePlan() {
  if(!state.job?.plan)throw Error('请先生成文稿与分镜。');
  if(state.saving)throw Error('正在保存修改，请稍候。');
  const job=state.job,duration=durationSettings(),durationChanged=durationSettingsChanged(),wasDirty=state.dirty;
  const payload=()=>JSON.stringify({job_id:job.id,plan:job.plan,brief:$('editorBrief').value,content_type:$('contentType').value,story_framework:$('storyFramework').value,...durationSettings(),...(job.editor_revision?{if_revision:job.editor_revision}:{})});
  const body=payload(),draftTicket=beginDraftSave(body);state.saving=true;updateControls();
  try{
  await requireDisplayServer();
  const saved=await api('/api/plan',{method:'POST',body});
  // This response belongs to the submitted job and version, even if the user
  // navigated away or continued typing while the request was in flight.
  const changedWhileSaving=state.job===job&&body!==payload();
  finishDraftSave(draftTicket,saved);
  if(state.job!==job)return false;
  state.job.request={...(state.job.request||{}),brief:$('editorBrief').value,script:saved.script??state.job.request?.script??'',_brief_revision:saved.brief_revision,_duration_revision:saved.duration_revision,content_type:$('contentType').value,story_framework:$('storyFramework').value,...duration};
  $('brief').value=$('editorBrief').value;state.job.status='prepared';state.job.error=null;state.job.recovery=null;state.job.can_export=false;
  if(wasDirty||changedWhileSaving||durationChanged){state.job.stage=null;if(state.job.review)state.job.review.stale=true;}
  if(state.job.final_review)state.job.final_review.stale=true;
  state.dirty=changedWhileSaving;if(changedWhileSaving)renderPlanReview();else renderEditor();renderOutput();updateControls();
  return !changedWhileSaving;
  }finally{state.saving=false;updateControls();}
}
$('savePlan').onclick=async()=>{try{const job=state.job,complete=await savePlan();if(state.job===job)toast(complete?'文稿与镜头修改已保存。':'已保存提交时的版本；刚才继续编辑的内容仍待保存。');}catch(error){toast(error.message);}};
$('renderButton').onclick=async()=>{
  if(state.rendering||state.active)return;
  const job=state.job;state.rendering=true;updateControls();
  try{
    validateDisplayForm();
    if(!await savePlan())return toast('当前任务或文稿已变化，请确认修改后再次生成。');
    await api('/api/render',{method:'POST',body:JSON.stringify({job_id:job.id,...modelSettings(),content_type:$('contentType').value,story_framework:$('storyFramework').value,...durationSettings(),display:displaySettings(),final_review:$('finalReview').checked,auto_repair:$('autoRepair').checked,speech:speechSettings(),...(job.editor_revision?{if_revision:job.editor_revision}:{})})});
    state.active=true;
    if(state.job===job){job.status='processing';renderOutput();tab('output');}
    updateControls();$('taskStatus').hidden=false;poll();
  }catch(error){toast(error.message);}finally{state.rendering=false;updateControls();}
};
$('replan').textContent='按文稿新建分镜';
$('reviewBanner').insertAdjacentHTML('beforebegin','<details id="editorBriefWrap" class="panel" hidden><summary>修改创作要求</summary><label for="editorBrief">受众、重点和画面要求</label><textarea id="editorBrief" rows="4" maxlength="20000"></textarea><p class="small muted">保存后按新要求重新复核；已生成的视频保留，重新生成后才能对应本次修改。</p></details>');
$('editorBrief').oninput=()=>{if(state.job){state.job.request={...(state.job.request||{}),brief:$('editorBrief').value};state.dirty=true;renderPlanReview();updateControls();renderMeasuredSegments(false);}};
$('replan').setAttribute('aria-describedby','replanHint');
$('reviewBanner').insertAdjacentHTML('beforebegin','<p id="replanHint" class="small muted" style="margin-bottom:16px">删改文稿后，可用“按文稿新建分镜”重新安排镜头：逐字保留当前文稿，复用本任务原始资料，另建任务。原任务与已有成片保留，新分镜确认后再制作。</p>');
$('replan').onclick=async()=>{
  if(state.active)return;
  try{
    if(!state.job?.plan)throw Error('请先生成可编辑的文稿。');
    const script=state.job.plan.blocks.map(block=>block.narration).join('\n\n');
    if(!script.trim())throw Error('请先填写要保留的文稿。');
    // New narration may invalidate old shot cues. Rebuild only from text and
    // original inputs; never save those invalid shots over the original plan.
    const {files=[],...original}=state.job.request||{};
    const body={...original,...modelSettings(),script,uploads:[],from_job:state.job.id,
      reuse_files:files.map((_,index)=>index),auto_render:false,
      content_type:$('contentType').value,story_framework:$('storyFramework').value,...durationSettings(),...speechSettings(),...displaySettings()};
    state.active=true;updateControls();await requireDisplayServer();
    const result=await api('/api/create',{method:'POST',body:JSON.stringify(body)});
    state.job={id:result.job_id};editorDraftURL(result.job_id);state.dirty=false;clearUploads();state.reuseFiles=[];
    renderUploads();renderEditor();renderOutput();updateControls();
    $('projectName').textContent='改稿新任务';$('taskStatus').hidden=false;tab('editor');
    toast('已按当前文稿新建分镜任务，文稿逐字保留；原任务和成片不变。');
    await refreshJobs();await poll();
  }catch(error){state.active=false;updateControls();toast(error.message);}
};
$('retryJob').onclick=async()=>{try{const action=state.job?.recovery?.action;if(action==='render')return await $('renderButton').onclick();if(action==='export')return await $('exportButton').onclick();if(!['resume','review'].includes(action))throw Error('当前任务没有可恢复的制作步骤。');if(state.dirty){if(action==='review')throw Error('文稿有未保存修改，请先保存并重新生成视频。');return await $('replan').onclick();}await requireDisplayServer();await api('/api/'+action,{method:'POST',body:JSON.stringify({job_id:state.job.id,...modelSettings(),...(action==='resume'?{content_type:$('contentType').value,story_framework:$('storyFramework').value,...durationSettings()}:{})})});state.active=true;state.job.status='processing';state.job.error=null;state.job.recovery=null;renderEditor();updateControls();$('taskStatus').hidden=false;toast(action==='review'?'正在重新复查已有成片，不重新生成配音或画面。':'已继续原任务，复用已读取的资料。');poll();}catch(error){toast(error.message);}};
$('retryReview').onclick=()=>$('retryJob').onclick();

$('outputMeta').insertAdjacentHTML('afterend','<p id="outputSpeechSettings" class="small muted" hidden></p>');
function speechDescription(voice,rate,base){
  const name=[...$('voice').options].find(option=>option.value===voice)?.textContent||voice||'音色未记录';
  return name+' · '+(voice?.startsWith('qwen:')?'本地配音配置':rate==='auto'?'自动节奏'+(base?' · 基础速度 '+base:''):rate?'语速 '+rate:'语速未记录');
}
function renderOutput() {
  const job=state.job;if(!job)return;
  $('outputTitle').textContent=job.plan?.title||job.legacy_plan?.title||job.publishing?.title||'成片预览';
  const report=job.report;
  $('outputMeta').textContent=report?`已生成：${report.duration_seconds.toFixed(1)} 秒 · ${report.resolution} · ${report.fps} fps · ${report.shots} 个镜头${report.voice?' · '+speechDescription(report.voice,report.rate,report.adaptive_base_rate):''}`:'分镜确认后，自动配音并合成视频。';
  const sameSpeech=report?.voice===$('voice').value&&(report.voice.startsWith('qwen:')||report.rate===config.rate&&(config.rate!=='auto'||report.adaptive_base_rate===config.adaptive_base_rate));
  $('outputSpeechSettings').hidden=Boolean(sameSpeech);
  $('outputSpeechSettings').textContent=(report?.voice?'待重新生成：':'下次生成设置：')+speechDescription($('voice').value,config.rate,config.adaptive_base_rate);
  const available=(job.can_export??['completed','review_needed'].includes(job.status))&&job.video_url;
  renderMeasuredSegments(available);$('videoTag').textContent=available?(job.status==='failed'?'成片已生成 · 导出未完成':job.status==='review_needed'?'待复核草稿':'已生成'):'待生成';$('videoPlayer').hidden=!available;$('videoEmpty').hidden=Boolean(available);
  if(available){if($('videoPlayer').getAttribute('src')!==job.video_url)$('videoPlayer').src=job.video_url;if(job.poster_url)$('videoPlayer').poster=job.poster_url;}
  else {$('videoPlayer').pause();$('videoPlayer').removeAttribute('src');}
  setPlaybackAudioJob(available?job:null);
  const prefix=`/files/${encodeURIComponent(job.id)}/`;
  renderResearch();renderFinalReview();$('exportButton').disabled=state.dirty||currentPlanBlocked()||state.active||!available;$('exportButton').textContent=job.recovery?.action==='export'?'重试导出所选格式':'导出所选格式';
  $('downloadLinks').innerHTML=(available?`<a href="${prefix}output/video.mp4" download>↓ 下载 MP4 成片</a><a href="${prefix}output/subtitles.srt" download>↓ 下载 SRT 字幕</a>`:'')+(job.plan||job.legacy_plan?`<a href="${prefix}narration.txt" download>↓ 下载中文讲解稿</a><a href="${prefix}evidence.json" download>↓ 查看资料依据与裁切记录</a>`:'<span class="muted">等待生成文件…</span>');
  if(available&&job.exports?.files&&!job.exports.stale){$('downloadLinks').innerHTML=job.exports.files.map(file=>`<a href="${prefix}${escapeHTML(file.path)}" download>↓ ${escapeHTML(file.name)}</a>`).join('')+`<a href="${prefix}narration.txt" download>↓ 中文讲解稿</a><a href="${prefix}evidence.json" download>↓ 资料依据</a>`;}
  if(available&&job.exports?.stale)$('downloadLinks').insertAdjacentHTML('beforeend','<p class="small muted">其他格式需要重新导出，之前的文件仍保留。</p>');
  if(job.research)$('downloadLinks').innerHTML+=`<a href="${prefix}research.md" download>↓ 研究笔记与来源</a>`;
  $('publishTitle').value=job.publishing?.title||job.plan?.title||'';$('publishDescription').value=job.publishing?.description||job.plan?.summary||'';
}
$('copyPublishing').onclick=async()=>{try{await navigator.clipboard.writeText($('publishTitle').value+'\n\n'+$('publishDescription').value);toast('标题与简介已复制。');}catch(_){toast('请在输入框中选择文字并复制。');}};

function openShot(bi,si) {
  state.shot=[bi,si];const shot=state.job.plan.blocks[bi].shots[si];state.originalBBox=[...shot.bbox];state.crop=shot.focus?.length===4?[...shot.focus]:shot.bbox.length===4?[...shot.bbox]:[0,0,1,1];
  $('shotFocus').checked=Boolean(shot.focus?.length);$('shotKeepFull').checked=Boolean(shot.keep_full);
  $('videoSubtitleSafe').checked=Boolean(shot.subtitle_safe);
  $('columnCropEnabled').checked=Boolean(shot.column_crop);$('columnCropSpec').value=shot.column_crop?JSON.stringify(shot.column_crop):'';
  $('shotSource').innerHTML='<option value="card">讲解卡片</option><option value="motion">动作与状态示意</option>'+(shot.kind==='diagram'?'<option value="diagram">原理动态图 · 按旁白推进</option>':'')+(state.job.sources||[]).filter(source=>['page','image','video'].includes(source.type)).map(source=>`<option value="${escapeHTML(source.id)}">${escapeHTML(source.name)}${source.page?' · 第'+source.page+'页':''}</option>`).join('');
  $('shotSource').value=['card','diagram','motion'].includes(shot.kind)?shot.kind:shot.source_id;$('shotIn').value=shot.in;$('shotDuration').value=shot.duration;$('shotLabel').value=shot.label;$('shotCue').value=shot.cue;$('shotCardText').value=shot.card_text;
  prepareVisualBeatEditor(shot);openMotionEditor(shot);renderMediaSelection(shot);updateShotSource();updateVisualBeatSource();$('shotDialog').showModal();if(shot.column_crop)updateColumnCropPreview().catch(()=>{});
}
function updateShotSource(){
  const source=(state.job.sources||[]).find(source=>source.id===$('shotSource').value),image=['page','image'].includes(source?.type),video=source?.type==='video';
  $('cropWrap').hidden=!(image||video);$('cropHint').hidden=!(image||video);$('focusControl').hidden=!image;$('keepControl').hidden=!video;
  $('cropHint').textContent=video?'在原片抽帧上拖选要保留的区域，再查看裁后画面。注意保留说明当前对象和条件所需的内容。':'拖选裁切范围；勾选高亮只加框，保留原裁图。需要去掉多余内容时，先取消勾选高亮，再拖选要保留的区域。';
  $('cardTextLabel').hidden=$('shotSource').value!=='card';$('shotIn').disabled=!video;
  if(image){$('cropImage').src=sourceURL(source.id);$('cropImage').onload=drawCrop;}
  showVideoCropControls(video);updateShotPreview();
}
$('shotSource').onchange=()=>{state.crop=[0,0,1,1];$('columnCropEnabled').checked=false;$('columnCropSpec').value='';updateShotSource();updateVisualBeatSource(true);};
function drawCrop(){const [x0,y0,x1,y1]=state.crop;$('cropBox').style.cssText=`left:${x0*100}%;top:${y0*100}%;width:${(x1-x0)*100}%;height:${(y1-y0)*100}%;`;}
let cropStart=null;
function cropPoint(event){const box=$('cropImage').getBoundingClientRect();return [Math.max(0,Math.min(1,(event.clientX-box.left)/box.width)),Math.max(0,Math.min(1,(event.clientY-box.top)/box.height))];}
$('cropWrap').onpointerdown=event=>{if($('columnCropEnabled').checked)return;event.preventDefault();cropStart=cropPoint(event);$('cropWrap').setPointerCapture(event.pointerId);};
$('cropWrap').onpointermove=event=>{if(!cropStart)return;const point=cropPoint(event);state.crop=[Math.min(cropStart[0],point[0]),Math.min(cropStart[1],point[1]),Math.max(cropStart[0],point[0]),Math.max(cropStart[1],point[1])];drawCrop();};
$('cropWrap').onpointerup=()=>{cropStart=null;invalidateVideoCropPreview();};
$('shotForm').onsubmit=async event=>{
  event.preventDefault();
  let columnCrop=null;
  let visualBeats=[];
  let motion=null,mediaSelection;
  try{visualBeats=readVisualBeats();motion=readMotionEditor();mediaSelection=readMediaSelection($('shotSource').value,Number($('shotIn').value),Number($('shotDuration').value));}catch(error){toast(error.message);return;}
  if($('columnCropEnabled').checked){try{columnCrop=await updateColumnCropPreview();if(!columnCrop)return;}catch(error){toast(error.message);return;}}
  const [bi,si]=state.shot,shot=state.job.plan.blocks[bi].shots[si],source=(state.job.sources||[]).find(source=>source.id===$('shotSource').value),focus=!columnCrop&&$('shotFocus').checked&&['page','image'].includes(source?.type);
  Object.assign(shot,{kind:['diagram','motion'].includes($('shotSource').value)?$('shotSource').value:source?.type||'card',source_id:source?.id||'',in:Number($('shotIn').value)||0,duration:Number($('shotDuration').value),bbox:columnCrop?[]:['page','image','video'].includes(source?.type)?(focus?(state.originalBBox.length===4?state.originalBBox:source.type==='page'?[0,0,1,1]:[]):[...state.crop]):[],column_crop:columnCrop,focus:focus?[...state.crop]:[],keep_full:source?.type==='video'&&$('shotKeepFull').checked,label:$('shotLabel').value,card_text:$('shotCardText').value,cue:$('shotCue').value});
  shot.motion=motion;Object.assign(shot,mediaSelection);
  shot.subtitle_safe=source?.type==='video'&&$('videoSubtitleSafe').checked;
  shot.visual_beats=visualBeats;
  if(shot.kind!=='diagram')shot.diagram=null;
  if(visualBeats.length){shot.bbox=[...visualBeatCrop];shot.focus=[];}
  state.dirty=true;$('shotDialog').close();renderEditor();updateControls();renderMeasuredSegments(false);
};

let previousActive=false;
async function poll(){if(state.polling)return;state.polling=true;try{const wasActive=state.active||previousActive;const result=await api('/api/status');state.active=result.active;updateControls();
  if(result.job_id&&(result.active||wasActive)){$('taskStatus').hidden=false;$('taskLogs').textContent=result.logs.join('\n');const stage=[...result.logs].reverse().find(line=>/^【(资料读取|文稿与分镜|成片与导出)】/.test(line));const match=stage?.match(/^【([^】]+)】\s*(.*)/);$('taskTitle').textContent=result.active?(match?match[1]+' · '+match[2]:'正在准备任务…'):'本次处理结束';$('progressFill').style.width=(result.active?({资料读取:20,文稿与分镜:50,成片与导出:85}[match?.[1]]||8):100)+'%';$('taskSpinner').hidden=!result.active;$('cancelTask').hidden=!result.active;
    // Global worker activity must not replace the editor's selected job. Its
    // plan, source URLs and visible controls all belong to the viewed job.
    if(wasActive&&!result.active){if(state.job?.id===result.job_id){await loadJob(result.job_id);if(state.job?.id===result.job_id)toast(state.job.status==='review_needed'&&state.job.stage==='plan_review'?'分镜待修改，具体问题已列在文稿与分镜中。':state.job.status==='completed'?'视频已生成。':state.job.status==='prepared'?'文稿与分镜已准备。':state.job.error||'任务已停止。');}await refreshJobs();}
  }previousActive=result.active;
}catch(error){console.error(error);}finally{state.polling=false;}}
$('cancelTask').onclick=async()=>{try{const result=await api('/api/cancel',{method:'POST',body:'{}'});toast(result.active?'已请求停止，正在等待制作进程结束。':result.requested?'已停止制作，资料和配音缓存保留。':'当前没有正在制作的任务。');await poll();}catch(error){toast(error.message);}};


function renderResearch(){
  const job=state.job,d=job?.research;if(!job){$('researchPanel').innerHTML='';return;}
  const labels={problem:'问题',prior_work:'已有方法',mechanism:'核心机制',results:'实验依据',limits:'局限',implementation:'项目实现'};
  const coverage=job.research_manifest?.media_coverage;
  const records=job.media_inventory?.records||[];
  const statusNames={downloaded_and_sampled:'已获取并抽帧',duplicate:'重复素材，已合并',unavailable:'未获取',failed:'下载失败',inspection_failed:'无法读取画面',not_reviewed:'未获取',excluded:'未采用',discovered:'已发现链接'};
  const count=value=>Number.isFinite(Number(value))?Math.max(0,Number(value)):0;
  const coverageHTML=coverage?`<section class="panel research-notes"><h3>素材获取</h3><p>发现 ${count(coverage.discovered)} 个链接 · 新获取 ${count(coverage.sampled)} 项 · 合并重复 ${count(coverage.duplicates)} 项 · 获取失败 ${count(coverage.unavailable)} 项 · 未尝试 ${count(coverage.not_reviewed)} 项</p><p>${coverage.independent_videos!=null?`可用视频 ${count(coverage.independent_videos)} 份（按文件内容去重）`:'旧任务未核对素材是否重复'}；抽帧只代表已查看部分画面。</p><details><summary>查看各项获取结果</summary>${records.map(r=>`<p><b>${escapeHTML(statusNames[r.status]||r.status)}：</b>${escapeHTML(r.label||r.url)}${r.reason?`<small>${escapeHTML(r.reason)}</small>`:''}</p>`).join('')}<a href="/files/${encodeURIComponent(job.id)}/analysis/research/media_inventory.json" target="_blank">完整记录</a></details>${(coverage.unavailable||coverage.not_reviewed)?'<p class="small muted">未获取的视频还不能用于剪辑。可将原片加入资料后重新准备文稿与分镜。</p>':''}</section>`:'';
  $('researchPanel').innerHTML=coverageHTML+(d?`<details class="panel research-notes"><summary>研究笔记 · ${escapeHTML(d.title)} · ${d.claims.length} 条有原文依据的解读</summary><p>${escapeHTML(d.project_identity)}</p><p><b>故事切入：</b>${escapeHTML(d.story_angle)}</p>${d.claims.map(c=>`<p><b>${escapeHTML(labels[c.topic]||c.topic)}：</b>${escapeHTML(c.explanation)}<small>依据：${escapeHTML(c.quote)}</small></p>`).join('')}<p><b>资料缺口：</b>${escapeHTML([...d.missing_information,...(job.research_manifest?.gaps||[])].join('；')||'未报告')}</p><a href="/files/${encodeURIComponent(job.id)}/research.md" download>下载完整笔记</a></details>`:'');
}
function renderFinalReview(){
  const r=state.job?.final_review;
  if(r?.stale){$('finalReviewPanel').innerHTML='<p class="notice warning">文稿、配音、画面设置或视频版本与复核记录不一致；请重新生成并复查。</p>';return;}
  if(r?.status==='unavailable'){$('finalReviewPanel').innerHTML=`<div class="notice error"><strong>成片已保留，内容复查未完成</strong><p>${escapeHTML(r.unavailable_reason||r.summary||'审核服务暂不可用。')}</p>${(r.issues||[]).map(issue=>`<p>${issue.severity==='error'?'需要处理':'提示'}：${escapeHTML(issue.reason)}</p>`).join('')}<p>${state.job.recovery?.action==='review'?'可以重试复查，无需重新生成配音和画面。':'成片的生成记录缺失或内容已经改变，请重新生成视频后复查。'}</p></div>`;return;}
  $('finalReviewPanel').innerHTML=r?`<details class="notice ${r.ready?'':'error'}" ${r.ready?'':'open'}><summary>${r.ready?'已完成两项成片复查':'成片仍有待处理问题'} · 第 ${r.round} 轮</summary><p>${escapeHTML(r.coverage)}</p>${r.issues.map(i=>`<p>${i.severity==='error'?'需要处理':'提示'}：${escapeHTML(i.reason)}</p>`).join('')}</details>`:'<p class="small muted">此任务尚无成片内容复查记录。</p>';
}
$('exportButton').onclick=async()=>{try{const selected=$('exportFormat').value;const formats=[...new Set([...(state.job.request?.export_formats||['mp4']),selected])];await api('/api/export',{method:'POST',body:JSON.stringify({job_id:state.job.id,export_formats:formats})});state.active=true;updateControls();$('taskStatus').hidden=false;toast('正在导出，完成后下载链接会自动更新。');poll();}catch(error){toast(error.message);}};
function restoreInputs(request={}){
  clearUploads();
  for(const id of ['brief','article','script'])$(id).value=request[id]||'';
  $('links').value=(request.links||[]).join('\n');
  rememberedTargetSeconds=request.seconds!==undefined?Number(request.seconds):(state.job?100:90);
  if(![...$('seconds').options].some(option=>Number(option.value)===rememberedTargetSeconds))$('seconds').add(new Option(`目标约 ${rememberedTargetSeconds} 秒`,rememberedTargetSeconds));
  $('seconds').value=request.duration_mode==='adaptive'||!state.job?'auto':String(rememberedTargetSeconds);updateDurationHint();
  state.mode=request.script?'script':'auto';
  document.querySelectorAll('[data-mode]').forEach(button=>button.classList.toggle('selected',button.dataset.mode===state.mode));
  $('autoText').hidden=state.mode!=='auto';$('scriptText').hidden=state.mode!=='script';
  for(const [id,key,fallback] of [['autoRender','auto_render',false],['autoRepair','auto_repair',false],['deepRead','deep_read',true],['webResearch','web_research',true],['finalReview','final_review',true]])$(id).checked=request[key]??fallback;
  state.reuseFiles=(request.files||[]).map((_,index)=>index);renderUploads();
  $('newTaskHint').hidden=!state.job;
  $('createButton').textContent=state.job?'用修改后的资料新建任务 ↗':'生成文稿与分镜 ↗';
  $('quickCreate').textContent=state.job?'用这些资料新建任务 ↗':'生成文稿与分镜 ↗';
}
$('paperScreeningBrief').onclick=()=>{
  const template='用途：论文初筛，帮助我判断是否精读。讲清必要背景、研究问题、方法怎样起作用，以及结果的适用范围和局限；按内容安排顺序，不套固定章节，不用无依据的评分或“必读”结论。';
  if(!$('brief').value.includes(template))$('brief').value=[$('brief').value.trim(),template].filter(Boolean).join('\n');
  $('brief').focus();
};
let appDefaults={name:'视频工坊',default_voice:'zh-CN-YunyangNeural',default_rate:'+50%'};
async function initialize(){
  try{
    const provided=await api('/api/app-config');appDefaults={...appDefaults,...provided};
    const name=String(appDefaults.name||'视频工坊');document.title=name+' · 视频创作工作台';$('appName').textContent=name;$('appBrand').setAttribute('aria-label',name+' 首页');
    if([...$('voice').options].some(option=>option.value===appDefaults.default_voice))$('voice').value=appDefaults.default_voice;
    const saved=storedSettings();
    if(!saved.rate&&[...$('rate').options].some(option=>option.value===appDefaults.default_rate))config.rate=appDefaults.default_rate;
  }catch(error){console.warn('Using built-in application defaults:',error.message);}
  settingsToForm();backendLabel();refreshPreviewSources();updateDisplayPreview();updateStoryHint();updateDurationHint();
  await refreshJobs();const initialJob=new URLSearchParams(location.search).get('job');if(initialJob)await loadJob(initialJob);else restoreInputDraft();
  await poll();setInterval(poll,1600);
}
if(!document.getElementById('startupFailure')?.open){
initializeShotPreviews();
initializeDirectorEditor();
initializeStorylineEditor();
initializeMotionEditor();
initializeVideoCropEditor();
initializeDraftRecovery();
$('speechRateHint').insertAdjacentHTML('afterend','<label id="adaptiveBaseWrap" hidden>自动节奏的基础速度<select id="adaptiveBaseRate"><option value="+25%">较舒缓 · +25%</option><option value="+40%" selected>流畅 · +40%</option><option value="+50%">快速 · +50%</option></select><span class="small muted">整段保持同一音色，仅在数字和术语处略微放慢。</span></label>');
$('adaptiveBaseRate').onchange=()=>{config.adaptive_base_rate=$('adaptiveBaseRate').value;persistSettings();renderOutput();};
initialize();
}
