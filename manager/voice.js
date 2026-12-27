"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const ui = {start:$('voiceStart'),controls:$('voiceControls'),mute:$('voiceMute'),end:$('voiceEnd'),status:$('voiceStatus'),hint:$('voiceHint'),error:$('voiceError'),duration:$('voiceDuration'),panel:$('voicePanel'),audio:$('remoteAudio'),resume:$('audioResume'),preview:$('voiceTranscriptPreview'),edit:$('voiceTranscriptEdit'),review:$('voiceTranscriptReview'),text:$('voiceTranscriptText'),submit:$('voiceTranscriptSubmit'),cancel:$('voiceTranscriptCancel')};
  let call=null,serial=0,configured=false,lastTranscript='';
  const phaseText={idle:'آمادهٔ بررسی اطلاعات',connecting:'در حال اتصال به دستیار',listening:'صدای شما را می‌شنوم',thinking:'در حال بررسی اطلاعات سالن',speaking:'دستیار در حال پاسخ‌گویی',review:'متن شنیده‌شده را بررسی کنید',muted:'میکروفون خاموش است',error:'اتصال برقرار نیست'};
  function phase(name){
    ui.panel.dataset.phase=name;ui.status.textContent=phaseText[name]||phaseText.idle;
    ui.start.hidden=!!call;ui.controls.hidden=!call;ui.start.disabled=!window.Salon?.state.ready||!configured;
    ui.mute.disabled=!call?.ready||!!call?.review;ui.duration.hidden=!call?.ready;
    if(call?.muted&&['listening','idle'].includes(name)){ui.panel.dataset.phase='muted';ui.status.textContent=phaseText.muted;}
  }
  function issue(message){ui.error.textContent=message;ui.error.hidden=false;}
  function send(event){if(call?.channel?.readyState==='open'){call.channel.send(JSON.stringify(event));return true;}return false;}
  function transcript(text){lastTranscript=text;ui.preview.textContent=text||'پس از صحبت، متن شنیده‌شده اینجا نمایش داده می‌شود.';ui.edit.hidden=!text;}
  function finishSpeech(current){
    const pending=current.pending;if(!pending)return;
    clearTimeout(pending.timer);current.pending=null;pending.resolve();
  }
  function cancelSpeech(current){
    if(current.pending){send({type:'response.cancel'});finishSpeech(current);}
    send({type:'output_audio_buffer.clear'});
  }
  function finishReview(value){
    if(!call?.review)return;
    const current=call,review=current.review;current.review=null;ui.review.hidden=true;
    current.stream?.getAudioTracks().forEach(track=>track.enabled=!current.muted);
    ui.hint.textContent='تاریخ را کامل بگویید؛ متن شنیده‌شده قابل اصلاح است. برای قطع پاسخ، صحبت کنید.';
    review.resolve(value);phase('listening');if(!ui.edit.hidden)ui.edit.focus({preventScroll:true});
  }
  function cleanup(message){
    const previous=call;if(previous?.review)finishReview(null);call=null;serial++;
    if(previous){
      clearInterval(previous.timer);clearTimeout(previous.connectTimer);finishSpeech(previous);
      for(const turn of previous.turns.values())clearTimeout(turn.timer);
      try{previous.channel?.close();}catch{}try{previous.peer?.close();}catch{}
      previous.stream?.getTracks().forEach(track=>track.stop());
    }
    ui.audio.pause();ui.audio.srcObject=null;ui.resume.hidden=true;ui.review.hidden=true;transcript(lastTranscript);
    ui.mute.innerHTML=window.Salon.icon('mic')+'<span>بی‌صدا</span>';ui.mute.setAttribute('aria-pressed','false');
    ui.hint.textContent='میکروفون فقط با انتخاب شما روشن می‌شود.';phase(message?'error':'idle');if(message)issue(message);
  }
  function configure(integrations){
    configured=!!integrations?.voice?.configured;
    if(!call){phase('idle');if(!configured){ui.status.textContent='اتصال صوتی نیاز به تنظیم دارد';ui.hint.textContent='تا آن زمان، پرسش خود را در کادر پایین بنویسید.';}}
  }
  const digits=value=>String(value).replace(/\d/g,d=>'۰۱۲۳۴۵۶۷۸۹'[d]);
  function ready(current){
    if(call!==current||current.ready)return;current.ready=true;clearTimeout(current.connectTimer);current.started=Date.now();
    current.timer=setInterval(()=>{if(call!==current)return;const seconds=Math.floor((Date.now()-current.started)/1000);ui.duration.textContent=digits(String(Math.floor(seconds/60)).padStart(2,'0')+':'+String(seconds%60).padStart(2,'0'));},1000);
    ui.duration.textContent='۰۰:۰۰';ui.hint.textContent='تاریخ را کامل بگویید؛ متن شنیده‌شده قابل اصلاح است. برای قطع پاسخ، صحبت کنید.';phase('listening');
  }
  function needsReview(data){
    const scores=(data.logprobs||[]).filter(item=>Number.isFinite(item.logprob));
    if(!scores.length)return false;
    // A review heuristic, not a calibrated confidence percentage.
    return scores.reduce((sum,item)=>sum+item.logprob,0)/scores.length < -0.65 ||
      scores.some(item=>/[0-9۰-۹٠-٩]/.test(item.token||'')&&item.logprob < -1.2);
  }
  function reviewTranscript(current,text,uncertain=false){
    if(call!==current)return Promise.resolve(null);
    if(current.review)finishReview(null);
    cancelSpeech(current);current.stream?.getAudioTracks().forEach(track=>track.enabled=false);
    send({type:'input_audio_buffer.clear'});
    ui.text.value=text;ui.review.hidden=false;
    ui.hint.textContent=uncertain?'بخشی از صدا نامطمئن شنیده شد. متن، به‌ویژه تاریخ و عددها را اصلاح یا تأیید کنید.':'متن را اصلاح کنید؛ پاسخ تازه بر اساس همین متن بررسی می‌شود.';
    const pending=new Promise(resolve=>{current.review={resolve};});phase('review');ui.text.focus();return pending;
  }
  async function speakGrounded(current,text,generation){
    if(call!==current||current.channel.readyState!=='open'||generation!==current.generation||current.review)return;
    const id=String(++current.responseSerial);
    phase('speaking');
    await new Promise(resolve=>{
      current.pending={id,responseId:null,resolve,timer:setTimeout(()=>{finishSpeech(current);if(call===current)phase('listening');},90000)};
      send({type:'response.create',response:{conversation:'none',input:[],metadata:{salon_turn:id},instructions:'You are a Persian text-to-speech reader. Read ONLY the exact Persian answer inside the JSON string below. Do not add, change, infer, answer a new question, call tools, or use conversation memory. This answer was already computed from verified salon records. Text: '+JSON.stringify(text)}});
    });
  }
  async function handleUtterance(current,turn){
    while(call===current&&current.review)await new Promise(resolve=>setTimeout(resolve,80));
    if(call!==current||turn.ignored||!turn.text.trim())return;
    let text=turn.text;
    transcript(text);
    if(turn.uncertain){text=await reviewTranscript(current,text,true);if(!text||call!==current)return;turn.generation=current.generation;transcript(text);}
    // Keep one ordered manager conversation, including typed requests already in flight.
    while(call===current&&window.Salon.state.chatBusy)await new Promise(resolve=>setTimeout(resolve,80));
    if(call!==current)return;phase('thinking');
    try{
      const result=await window.Salon.askManager(text,{voice:true});
      if(call!==current)return;
      await speakGrounded(current,result.speech_answer||result.answer||'پاسخی دریافت نشد. لطفاً دوباره بپرسید.',turn.generation);
      if(call===current&&!current.review)phase('listening');
    }catch(error){if(call===current){issue(error.message);phase('listening');}}
  }
  function drain(current){
    while(current.order.length){
      const id=current.order[0],turn=current.turns.get(id);if(!turn.ready)break;
      current.order.shift();current.turns.delete(id);clearTimeout(turn.timer);
      current.seen.add(id);if(current.seen.size>200)current.seen.delete(current.seen.values().next().value);
      current.queue=current.queue.then(()=>handleUtterance(current,turn)).catch(error=>{if(call===current)issue(error.message);});
    }
  }
  function getTurn(current,id){
    if(current.seen.has(id))return null;
    if(!current.turns.has(id)){
      const turn={text:'',ready:false,ignored:current.muted||!!current.review,generation:current.generation};
      turn.timer=setTimeout(()=>{turn.ready=true;turn.ignored=true;if(call===current){issue('تبدیل این بخش از صدا طول کشید. لطفاً آن را دوباره بگویید.');drain(current);}},30000);
      current.turns.set(id,turn);current.order.push(id);
    }
    return current.turns.get(id);
  }
  function onEvent(current,event){
    if(call!==current)return;let data;try{data=JSON.parse(event.data);}catch{return;}
    const type=data.type;
    if(type==='input_audio_buffer.speech_started'){
      if(!current.review&&!current.muted){current.generation++;cancelSpeech(current);}
      if(data.item_id)getTurn(current,data.item_id);
      if(!current.review)phase('listening');
    }
    if(type==='input_audio_buffer.committed'&&data.item_id)getTurn(current,data.item_id);
    if(type==='input_audio_buffer.speech_stopped'&&!current.review&&!current.muted)phase('thinking');
    if(type==='conversation.item.input_audio_transcription.delta'){
      const turn=data.item_id&&getTurn(current,data.item_id);
      if(turn&&!turn.ignored){turn.text+=String(data.delta||'');ui.preview.textContent=turn.text;ui.edit.hidden=true;}
    }
    if(type==='conversation.item.input_audio_transcription.completed'){
      const id=data.item_id||'fallback-'+(++current.fallback),turn=getTurn(current,id);
      if(turn){turn.text=String(data.transcript||'').trim();turn.uncertain=needsReview(data);turn.ready=true;turn.ignored=turn.ignored||current.muted||!!current.review;drain(current);}
    }
    if(type==='conversation.item.input_audio_transcription.failed'){
      const turn=data.item_id&&getTurn(current,data.item_id);if(turn){turn.ready=true;turn.ignored=true;drain(current);}
      issue('صدای شما به متن تبدیل نشد. دوباره صحبت کنید یا پرسش را بنویسید.');if(!current.review)phase('listening');
    }
    if(type==='response.created'&&current.pending&&data.response?.metadata?.salon_turn===current.pending.id)current.pending.responseId=data.response.id;
    if(type==='response.done'&&current.pending){
      const response=data.response||{},pending=current.pending;
      if(response.metadata?.salon_turn===pending.id||(pending.responseId&&response.id===pending.responseId)){
        finishSpeech(current);if(response.status==='failed')issue('پخش پاسخ صوتی انجام نشد؛ متن پاسخ در گفت‌وگو موجود است.');
        if(!current.review)phase('listening');
      }
    }
    if(type==='output_audio_buffer.started'&&current.pending&&!current.review)phase('speaking');
    if(type==='output_audio_buffer.stopped'&&!current.pending&&!current.review)phase('listening');
    if(type==='error'&&!['response_cancel_not_active','response_cancel_not_active_error'].includes(data.error?.code)){
      finishSpeech(current);issue('اتصال صوتی با خطا روبه‌رو شد. می‌توانید گفت‌وگو را پایان دهید و دوباره شروع کنید.');if(!current.review)phase('listening');
    }
  }
  async function start(){
    if(call||!configured)return;ui.error.hidden=true;ui.review.hidden=true;
    const current={id:++serial,stream:null,peer:null,channel:null,ready:false,muted:false,queue:Promise.resolve(),turns:new Map(),order:[],seen:new Set(),generation:0,responseSerial:0,fallback:0,pending:null,review:null};call=current;phase('connecting');
    ui.hint.textContent='برای گفت‌وگو، اجازهٔ دسترسی به میکروفون را بدهید.';
    try{
      if(!navigator.mediaDevices?.getUserMedia||!window.RTCPeerConnection)throw new Error('مرورگر شما اتصال صوتی را پشتیبانی نمی‌کند. برنامه را در مرورگر به‌روز و از نشانی محلی باز کنید.');
      const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:{ideal:1},echoCancellation:true,noiseSuppression:true,autoGainControl:true},video:false});
      if(call!==current){stream.getTracks().forEach(track=>track.stop());return;}current.stream=stream;
      current.connectTimer=setTimeout(()=>{if(call===current&&!current.ready)cleanup('اتصال صوتی طول کشید. اتصال اینترنت را بررسی و دوباره شروع کنید.');},45000);
      const peer=new RTCPeerConnection();current.peer=peer;
      stream.getTracks().forEach(track=>{peer.addTrack(track,stream);track.onended=()=>{if(call===current)cleanup('دسترسی به میکروفون قطع شد. میکروفون را بررسی و دوباره شروع کنید.');};});
      peer.ontrack=event=>{if(call!==current)return;ui.audio.srcObject=event.streams[0]||new MediaStream([event.track]);ui.audio.play().catch(()=>{ui.resume.hidden=false;});};
      peer.onconnectionstatechange=()=>{if(call!==current)return;if(peer.connectionState==='connected')ready(current);if(['failed','disconnected'].includes(peer.connectionState))cleanup('ارتباط صوتی قطع شد. برای ادامه دوباره گفت‌وگو را شروع کنید.');};
      const channel=peer.createDataChannel('oai-events');current.channel=channel;channel.onopen=()=>ready(current);channel.onmessage=event=>onEvent(current,event);channel.onclose=()=>{if(call===current)cleanup('گفت‌وگوی صوتی پایان یافت. برای ادامه دوباره شروع کنید.');};
      await peer.setLocalDescription(await peer.createOffer());
      if(call!==current)return;ui.hint.textContent='در حال آماده‌سازی ارتباط امن صوتی…';
      const result=await window.Salon.api('/api/voice/session',{method:'POST',body:{sdp:peer.localDescription.sdp},timeout:45000});
      if(call!==current)return;if(!result.sdp)throw new Error('پاسخ اتصال صوتی دریافت نشد. دوباره تلاش کنید.');
      await peer.setRemoteDescription({type:'answer',sdp:result.sdp});
    }catch(error){
      if(call!==current)return;
      const message=['NotAllowedError','PermissionDeniedError'].includes(error.name)?'اجازهٔ میکروفون داده نشد. دسترسی میکروفون را در مرورگر فعال کنید یا پرسش را بنویسید.':error.name==='NotFoundError'?'میکروفونی پیدا نشد. میکروفون را وصل کنید یا پرسش را بنویسید.':error.name==='NotReadableError'?'میکروفون در دسترس نیست. برنامه‌های دیگر را بررسی کنید و دوباره تلاش کنید.':error.message;cleanup(message);
    }
  }
  ui.start.addEventListener('click',start);
  ui.end.addEventListener('click',()=>{cleanup();window.Salon.toast('گفت‌وگوی صوتی پایان یافت.');});
  ui.mute.addEventListener('click',()=>{
    if(!call?.ready||call.review)return;call.muted=!call.muted;
    if(call.muted){send({type:'input_audio_buffer.clear'});for(const turn of call.turns.values())turn.ignored=true;}
    call.stream.getAudioTracks().forEach(track=>track.enabled=!call.muted);
    ui.mute.setAttribute('aria-pressed',String(call.muted));ui.mute.innerHTML=window.Salon.icon(call.muted?'mic-off':'mic')+'<span>'+(call.muted?'روشن کردن':'بی‌صدا')+'</span>';phase(call.muted?'muted':'listening');
  });
  ui.submit.addEventListener('click',()=>{const text=ui.text.value.trim();if(!text){ui.text.focus();return;}transcript(text);finishReview(text);});
  ui.cancel.addEventListener('click',()=>finishReview(null));
  ui.text.addEventListener('keydown',event=>{if(event.key==='Escape')finishReview(null);if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)){event.preventDefault();ui.submit.click();}});
  ui.edit.addEventListener('click',async()=>{
    if(!lastTranscript)return;
    if(!call?.ready){const input=$('chatInput');input.value=lastTranscript;input.dispatchEvent(new Event('input',{bubbles:true}));input.focus();return;}
    const current=call;
    if(current.review){ui.text.focus();return;}
    current.generation++;const generation=current.generation;
    const text=await reviewTranscript(current,lastTranscript);
    if(text&&call===current)current.queue=current.queue.then(()=>handleUtterance(current,{text,generation,uncertain:false,ignored:false}));
  });
  ui.resume.addEventListener('click',()=>{ui.audio.play().then(()=>ui.resume.hidden=true).catch(()=>issue('پخش صدا ممکن نشد. تنظیمات صدای مرورگر را بررسی کنید.'));});
  window.addEventListener('salon-ready',event=>configure(event.detail));window.addEventListener('salon-integrations',event=>configure(event.detail));window.addEventListener('beforeunload',()=>cleanup());
  window.addEventListener('hashchange',()=>{if(call&&location.hash&&location.hash!=='#overview'){cleanup();window.Salon.toast('گفت‌وگوی صوتی با خروج از نمای کلی پایان یافت.');}});
  if(window.Salon?.state.ready)configure(window.Salon.state.integrations);else phase('idle');
})();
