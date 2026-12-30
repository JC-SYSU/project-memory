// The input lives in an inert textarea, never in executable source.
(() => {
  const source = document.querySelector('#payload');
  const rows = JSON.parse(source.value);
  source.remove();
  const md = markdownit({html:false,linkify:true,breaks:false});
  const esc = md.utils.escapeHtml;
  md.renderer.rules.image = (tokens,i) => '<span class="image">▧ '+esc(tokens[i].content || '图片')+'</span>';
  md.core.ruler.after('inline','task boxes',state => {
    const ts=state.tokens;
    for(let i=2;i<ts.length;i++){
      if(ts[i].type!=='inline'||ts[i-1].type!=='paragraph_open'||ts[i-2].type!=='list_item_open')continue;
      const first=ts[i].children?.[0];
      if(first?.type==='text' && /^\[[ xX]\]\s/.test(first.content)){
        const box=new state.Token('task_box','',0);box.content=first.content[1]!==' ' ? '☑' : '☐';
        first.content=first.content.slice(4);ts[i].children.unshift(box);
      }
    }
  });
  md.renderer.rules.task_box=(ts,i)=>'<span class="box">'+ts[i].content+'</span> ';
  const stack=document.querySelector('main'), earlier=document.querySelector('#earlier');
  const mode=document.body.className, chat=mode==='chat', revision=Number(document.body.dataset.revision);
  const copyGlyph='<rect x="7" y="7" width="10" height="10" rx="2"/><path d="M4 12H3V5a2 2 0 0 1 2-2h7v1"/>';
  const downloadGlyph='<path d="M10 2v10m-4-4 4 4 4-4M3 12v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3"/>';
  function actionButton(row,action){
    const button=document.createElement('button'), download=action==='exportBubble';
    const label=download?'导出 Markdown 到下载目录':'复制 Markdown', icon=download?downloadGlyph:copyGlyph;
    button.type='button';button.className=download?'bubble-export':'bubble-copy';
    function paint(glyph,title){
      button.innerHTML='<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+glyph+'</svg>';
      button.title=title;button.setAttribute('aria-label',title);
    }
    paint(icon,label);
    let reset;
    button.onclick=async()=>{
      // Use the source, not rendered text: block fences, links and whitespace are part of the message.
      clearTimeout(reset);button.disabled=true;
      const result=await window.webkit.messageHandlers[action].postMessage({revision,body:row.body,mine:!!row.mine}).catch(()=>false);
      button.disabled=false;
      const success=download?'已保存到下载目录：'+result:'已复制 Markdown';
      const failure=download?'导出失败，请检查下载目录的写入权限':'复制失败';
      paint(result?'<path d="m4 10 4 4 8-8"/>':'<path d="M10 4v8m0 4h.01"/>',result?success:failure);
      reset=setTimeout(()=>paint(icon,label),result?1600:4500);
    };
    return button;
  }
  function row(r){
    const item=document.createElement('section');
    item.className='entry '+(r.mine?'mine ':'')+(r.source?'source':'');
    if(r.label){const label=document.createElement('small');label.textContent=r.label;item.append(label)}
    const body=document.createElement('div');body.className='md';
    if(chat || mode==='excerpt'){
      const bubble=document.createElement('div');bubble.className='bubble';
      const rail=document.createElement('div');rail.className='copy-rail';
      rail.append(actionButton(r,'copyBubble'));
      const content=document.createElement('div');content.className='message-content';
      content.innerHTML=md.render(r.body);
      const actions=document.createElement('div');actions.className='bubble-actions';
      actions.append(actionButton(r,'copyBubble'),actionButton(r,'exportBubble'));
      body.append(content,actions);bubble.append(body,rail);item.append(bubble);
    }else{body.innerHTML=md.render(r.body);item.append(body)}
    return item;
  }
  let start=Number(document.body.dataset.start);
  function prepend(batch,next){
    const old=stack.firstElementChild,top=old?.getBoundingClientRect().top;
    const fragment=document.createDocumentFragment();
    batch.forEach(r=>fragment.append(row(r)));stack.prepend(fragment);start=next;
    earlier.hidden=!start;
    if(old) window.scrollBy(0,old.getBoundingClientRect().top-top);
    else if(chat)window.scrollTo(0,document.documentElement.scrollHeight);
  }
  // Serialize clicks so two rapid requests never prepend the same page twice.
  let paging=Promise.resolve();
  earlier.onclick=()=>{paging=paging.then(async()=>{
    if(!start)return;
    const page=await window.webkit.messageHandlers.earlierPage.postMessage({revision,before:start});
    prepend(page.rows,page.start);
  }).catch(()=>{});};
  const target=Number(document.body.dataset.anchor),count=Number(document.body.dataset.count);
  const later=document.querySelector('#later');
  let end=start+rows.length;
  later.hidden=end>=count;
  later.onclick=()=>{paging=paging.then(async()=>{
    if(end>=count)return;
    const page=await window.webkit.messageHandlers.earlierPage.postMessage({revision,after:end});
    page.rows.forEach(r=>stack.append(row(r)));end+=page.rows.length;later.hidden=end>=count;
  }).catch(()=>{});};
  prepend(rows,start);
  if(chat && target>=start && target<end){
    const match=stack.children[target-start];
    match.classList.add('source');match.scrollIntoView({block:'start'});
  }
  if(chat && window.webkit?.messageHandlers.transcriptPainted){
    requestAnimationFrame(()=>requestAnimationFrame(()=>window.webkit.messageHandlers.transcriptPainted.postMessage(revision)));
  }
  // Keep the source action beside short notes; allow long notes to scroll.
  if(document.body.className==='note' && window.webkit?.messageHandlers.noteHeight){
    new ResizeObserver(()=>window.webkit.messageHandlers.noteHeight.postMessage(stack.getBoundingClientRect().height)).observe(stack);
  }
})();
