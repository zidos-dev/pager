/* Меню «Фокус»: перенос lab-menu.js, утверждённые menu=c, meta=a, press=a.
   Без лабораторных флагов и долгого нажатия в списке; действия вызывают кнопки продукта. */
(function(){
  "use strict";
  var de=document.documentElement, $=function(id){return document.getElementById(id);};
  var more=$("s-more"); if(!more) return;
  var lmore=$("list-more"), anchor=more;   /* anchor — кнопка, из которой открыто меню: «⋯» сессии или «⋯» шапки списка */
  var RU=function(){return /^ru/i.test(de.lang||"");};
  var S={open:false,ctx:null,closeTimer:0,eatMore:false,sliding:false,hl:-1,rows:[]};
  var DICT={ru:{n:"Уведомления",ren:"Переименовать",arch:"Убрать в архив",rest:"Вернуть из архива",stop:"Остановить",on:"включены",off:"выключены"},
            en:{n:"Notifications",ren:"Rename",arch:"Archive",rest:"Restore from archive",stop:"Stop",on:"on",off:"off"}};
  var D=function(k){return DICT[RU()?"ru":"en"][k];};

  function hap(kind){ try{ var h=window.Telegram&&window.Telegram.WebApp&&window.Telegram.WebApp.HapticFeedback; if(!h) return; if(kind==="sel") h.selectionChanged(); else h.impactOccurred("light"); }catch(e){} }

  var root=document.createElement("div"); root.className="mn-root"; root.hidden=true;
  root.innerHTML='<div class="mn-catch"></div><div class="mn-back"></div><div class="mn-dyn"></div>';
  document.body.appendChild(root);
  var catcher=root.firstChild, dyn=root.lastChild;

  var P={
    bell:'<path d="M6 16v-5a6 6 0 1 1 12 0v5l1.5 2h-15L6 16Z"/><path d="M10 20.5a2.2 2.2 0 0 0 4 0"/>',
    bellOff:'<path d="M6 16v-5a6 6 0 0 1 .8-3M9 5.2A6 6 0 0 1 18 11v5l1.5 2H8"/><path d="M10 20.5a2.2 2.2 0 0 0 4 0"/><path d="M4 4l16 16"/>',
    pencil:'<path d="M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19l-4 1Z"/><path d="M14.5 6.5l3 3"/>',
    archive:'<path d="M3.5 6.5h17v3.5h-17z"/><path d="M5 10v8a1.5 1.5 0 0 0 1.5 1.5h11A1.5 1.5 0 0 0 19 18v-8"/><path d="M10 14h4"/>',
    restore:'<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4.5V8.5h4"/>',
    chat:'<path d="M5 18.5V7a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H8.2L5 18.5Z"/>',
    stop:'<circle cx="12" cy="12" r="9"/><rect x="9" y="9" width="6" height="6" rx="1.2"/>',
    bots:'<rect x="5" y="8" width="14" height="11" rx="3"/><path d="M12 8V5M9.5 13.5h.01M14.5 13.5h.01"/><circle cx="12" cy="4" r="1"/>',
    lock:'<rect x="5" y="10.5" width="14" height="9.5" rx="2.5"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
    model:'<path d="M4 7h9M18 7h2M4 17h2M11 17h9"/><circle cx="15.5" cy="7" r="2.5"/><circle cx="8.5" cy="17" r="2.5"/>',
    quota:'<path d="M4 19V5M4 19h16"/><path d="M8 15v-4M12 15V8M16 15v-6"/>'
  };
  function ic(n){ return '<svg class="mn-ic" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">'+P[n]+'</svg>'; }
  var esc=function(t){return String(t==null?"":t).replace(/[&<>"]/g,function(c){return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c];});};

  /* ---------- модель: что показать ---------- */
  function model(){
    var w=$("a-watch"), val=(w.querySelector(".aval")||{}).textContent||"";
    var lab=Array.prototype.filter.call(w.childNodes,function(n){return n.nodeType===3;}).map(function(n){return n.textContent;}).join("").trim()||D("n");
    var at=$("a-arch").textContent.trim();
    return {watched:/^(on|вкл)/i.test(val.trim()),wlabel:lab,wval:val.trim(),rlabel:$("a-rename").textContent.trim()||D("ren"),
      restore:/restore|верн/i.test(at),alabel:at,stopHidden:$("a-stop").hidden,slabel:$("a-stop").textContent.trim()||D("stop"),
      meta:($("s-meta").textContent||"").trim(),topicHidden:$("a-topic").hidden,tlabel:$("a-topic").textContent.trim()};
  }
  function rowHtml(r,i){
    return '<button type="button" class="mn-row'+(r.dng?" dng":"")+'" role="menuitem" tabindex="-1" data-k="'+r.k+'" style="--i:'+i+'">'+ic(r.icon)+
      '<span class="mn-tx"><b>'+esc(r.label)+'</b>'+(r.sub?'<small>'+esc(r.sub)+'</small>':'')+'</span></button>';
  }
  /* меню шапки списка: строки берут подписи у скрытых кнопок и листа квот, действие — их же клик */
  var LIST=[["bots","bots","bots-btn"],["perms","lock","perms-btn"],["model","model","model-btn"],["quota","quota","quota"]];
  function listRows(){
    var q=$("quota-sheet"), qh=q&&q.querySelector("h3");
    return [LIST.filter(function(r){ var b=$(r[2]); return b&&(r[0]!=="quota"||(!b.hidden&&qh)); }).map(function(r){
      var b=$(r[2]); return {k:r[0],icon:r[1],label:r[0]==="quota"?qh.textContent.trim():(b.getAttribute("aria-label")||"")}; }).concat([{k:"guide",icon:"chat",label:RU()?"Гайд":"Guide"}]),[]];
  }
  function rowsOf(m){
    var g1=(m.topicHidden?[]:[{k:"topic",icon:"chat",label:m.tlabel}]).concat([{k:"watch",icon:m.watched?"bell":"bellOff",label:m.wlabel,sub:m.wval},{k:"rename",icon:"pencil",label:m.rlabel},{k:"arch",icon:m.restore?"restore":"archive",label:m.alabel}]);
    var g2=m.stopHidden?[]:[{k:"stop",icon:"stop",label:m.slabel,dng:true}];
    return [g1.concat([{k:"guide",icon:"chat",label:RU()?"Гайд":"Guide"}]),g2];
  }

  /* ---------- построение и геометрия ---------- */
  var menu=null;
  function build(ctx){
    var m=ctx.list?{meta:""}:model(), gs=ctx.list?listRows():rowsOf(m), i=0;
    dyn.replaceChildren();
    menu=document.createElement("div"); menu.className="mn-menu mn-glass"; menu.id="session-menu"; menu.setAttribute("role","menu");
    menu.setAttribute("aria-label",RU()?"Настройки":"Settings");
    gs.forEach(function(g,gi){
      if(!g.length) return;
      var el=document.createElement("div"); el.className="mn-grp"; el.setAttribute("role","group");
      var h="";
      if(gi===0&&m.meta) h+='<p class="mn-meta" role="presentation">'+esc(m.meta)+'</p>';
      g.forEach(function(r){ h+=rowHtml(r,i++); });
      el.innerHTML=h; menu.appendChild(el);
    });
    dyn.appendChild(menu);
    S.rows=Array.prototype.slice.call(menu.querySelectorAll(".mn-row"));
    S.hl=-1;
  }
  function place(ctx){
    var vw=innerWidth, vh=innerHeight, W=Math.min(250,vw-24);
    var r=ctx.rect, gap=8;
    var h=menu.offsetHeight, left=Math.max(12,Math.min(r.right-W,vw-12-W)), top=r.bottom+gap, above=false;
    if(top+h>vh-12){ if(r.top-gap-h>=12){ top=r.top-gap-h; above=true; } else top=Math.max(12,vh-12-h); }
    menu.style.left=left+"px"; menu.style.top=top+"px";
    var ax=Math.max(0,Math.min(W,(r.left+r.width/2)-left));
    menu.style.setProperty("--mn-ox",ax+"px"); menu.style.setProperty("--mn-oy",above?"100%":"0px");
  }
  function addClone(ctx){
      var b=document.createElement("button"); b.type="button"; b.className="mn-clone"; b.tabIndex=-1; b.setAttribute("aria-hidden","true"); b.innerHTML=anchor.innerHTML;
      var r2=ctx.rect; b.style.cssText="left:"+r2.left+"px;top:"+r2.top+"px;width:"+r2.width+"px;height:"+r2.height+"px";
      b.addEventListener("click",function(e){ close({focus:e.detail===0}); });
      dyn.insertBefore(b,menu); de.classList.add("mn-opening");
  }

  /* ---------- открыть / закрыть ---------- */
  function open(ctx){
    clearTimeout(S.closeTimer);
    var closing=!root.hidden&&!S.open;
    S.open=true;
    if(closing){ refresh(); }   /* прерванное закрытие: продолжаем с текущего состояния, без пересборки */
    else{
      cleanup();
      anchor=ctx.list?lmore:more; ctx.rect=ctx.rect||anchor.getBoundingClientRect();
      S.ctx=ctx; root.hidden=false; build(ctx); addClone(ctx); place(ctx);
      void root.offsetWidth;
    }
    root.classList.add("mn-on");
    anchor.setAttribute("aria-expanded","true");
    hap();
    if(ctx.kb&&S.rows[0]) S.rows[0].focus({preventScroll:true});
  }
  function cleanup(){
    de.classList.remove("mn-opening"); dyn.replaceChildren(); menu=null; S.rows=[]; S.hl=-1;
  }
  function close(o){
    o=o||{};
    if(!S.open) return;
    S.open=false; S.sliding=false;
    root.classList.remove("mn-on");
    anchor.setAttribute("aria-expanded","false");
    clearTimeout(S.closeTimer);
    S.closeTimer=setTimeout(function(){ root.hidden=true; cleanup(); },320);
    if(o.focus) try{ anchor.focus({preventScroll:true}); }catch(e){}
  }
  function closeNow(){
    cancelHold(); clearTimeout(S.closeTimer); S.open=false; S.sliding=false; sw=null;
    root.classList.remove("mn-on"); root.hidden=true;
    anchor.setAttribute("aria-expanded","false"); cleanup();
  }
  function refresh(){
    if(!menu||!S.ctx) return;
    var m=model(), w=menu.querySelector('[data-k="watch"]');
    if(w){ w.querySelector("b").textContent=m.wlabel; var sm=w.querySelector("small"); if(sm) sm.textContent=m.wval; w.querySelector("svg").outerHTML=ic(m.watched?"bell":"bellOff"); }
    var a=menu.querySelector('[data-k="arch"]');
    if(a){ a.querySelector("b").textContent=m.alabel; a.querySelector("svg").outerHTML=ic(m.restore?"restore":"archive"); }
  }
  /* значения строк следят за кнопками продукта (нажатие «Уведомлений» перерисовывает вторую строку) */
  try{
    var mo=new MutationObserver(function(){ if(S.open) refresh(); });
    ["a-watch","a-arch","a-rename"].forEach(function(id){ mo.observe($(id),{childList:true,subtree:true,characterData:true}); });
  }catch(e){}

  /* Действия остаются у продукта; переключатель сохраняет меню открытым. */
  function activate(row,kb){
    var k=row.dataset.k;
    if(k==="guide"){ closeNow(); anchor.focus({preventScroll:true}); document.dispatchEvent(new Event("pager:guide")); return; }
    if(S.ctx&&S.ctx.list){ close({focus:false}); hap(); try{ $("list-more").focus({preventScroll:true}); }catch(e){} $(LIST.filter(function(r){return r[0]===k;})[0][2]).click(); return; }
    if(k==="watch"){ $("a-watch").click(); return; }
    close({focus:!!kb&&k!=="rename"}); hap();
    $({topic:"a-topic",rename:"a-rename",arch:"a-arch",stop:"a-stop"}[k]).click();
  }
  dyn.addEventListener("click",function(e){
    var row=e.target.closest&&e.target.closest(".mn-row"); if(!row||!S.open) return;
    e.preventDefault(); activate(row,e.detail===0);
  });
  catcher.addEventListener("pointerdown",function(e){ e.preventDefault(); close({focus:false}); });

  /* ---------- клик по «⋯» ---------- */
  window.addEventListener("click",function(e){
    var el=e.target; if(!el||!el.closest) return;
    // До capture-обработчика слоёв: закрытие меню не должно запускать свёртку экрана.
    if(S.open&&el.closest("#session-screen [data-back]")){
      e.stopImmediatePropagation(); e.preventDefault(); close({focus:true}); return;
    }
    var isList=!!el.closest("#list-more");
    if(!isList&&!el.closest("#s-more")) return;
    e.stopImmediatePropagation(); e.preventDefault();
    if(S.eatMore){ S.eatMore=false; return; }
    if(S.open) close({focus:e.detail===0}); else open({kb:e.detail===0,list:isList});
  },true);

  /* ---------- клавиатура ---------- */
  window.addEventListener("keydown",function(e){
    if(!S.open) return;
    var k=e.key;
    if(k==="Escape"){ e.preventDefault(); e.stopPropagation(); close({focus:true}); return; }
    if(k==="Tab"){ close({focus:true}); return; }
    var n=S.rows.length; if(!n) return;
    var i=S.rows.indexOf(document.activeElement);
    if(k==="ArrowDown"){ i=i<0?0:(i+1)%n; }
    else if(k==="ArrowUp"){ i=i<0?n-1:(i-1+n)%n; }
    else if(k==="Home"){ i=0; } else if(k==="End"){ i=n-1; } else return;
    e.preventDefault(); S.rows[i].focus({preventScroll:true});
  },true);

  /* ---------- скольжение пальца и свайп вниз ---------- */
  function setHl(i){
    if(i===S.hl) return;
    S.rows.forEach(function(r,j){ r.classList.toggle("hl",j===i); });
    if(i>=0) hap("sel"); S.hl=i;
  }
  function slideMove(x,y){
    var el=document.elementFromPoint(x,y), row=el&&el.closest&&el.closest(".mn-row");
    setHl(row?S.rows.indexOf(row):-1);
  }
  function slideEnd(){
    S.sliding=false;
    var i=S.hl, row=i>=0?S.rows[i]:null; setHl(-1);
    if(row&&S.open) activate(row);
  }
  var hold=null;
  more.addEventListener("pointerdown",function(e){
    if(S.open||(e.pointerType==="mouse"&&e.button!==0)) return;
    hold={x:e.clientX,y:e.clientY,t:setTimeout(function(){ if(!hold) return; S.sliding=true; S.eatMore=true; setTimeout(function(){S.eatMore=false;},1500); open({}); },260)};
  });
  function cancelHold(){ if(hold){ clearTimeout(hold.t); hold=null; } }
  addEventListener("pointermove",function(e){
    if(S.sliding&&S.open){ slideMove(e.clientX,e.clientY); return; }
    if(hold&&Math.hypot(e.clientX-hold.x,e.clientY-hold.y)>10) cancelHold();
  },true);
  addEventListener("pointerup",function(){ cancelHold(); if(S.sliding){ setTimeout(slideEnd,0); } },true);
  addEventListener("pointercancel",function(){ cancelHold(); if(S.sliding){ S.sliding=false; setHl(-1); } },true);
  var sw=null;
  dyn.addEventListener("pointerdown",function(e){ if(S.sliding) return; sw={x:e.clientX,y:e.clientY}; });
  addEventListener("pointermove",function(e){ if(!sw||!S.open) return; var dy=e.clientY-sw.y, dx=e.clientX-sw.x; if(dy>48&&dy>Math.abs(dx)*1.5){ sw=null; close({focus:false}); } },true);
  addEventListener("pointerup",function(){ sw=null; },true);

  /* Нативная BackButton закрывает меню первым; уход на другой экран убирает слой. */
  document.addEventListener("session:back",function(e){
    if(S.open){ e.preventDefault(); close({focus:true}); }
  });
  // popstate и Telegram BackButton проходят через session:back в продукте.
  var screen=$("session-screen");
  var navigationObserver=new MutationObserver(function(){
    if(screen.hidden||!$("sub-screen").hidden||!$("new-screen").hidden) closeNow();
  });
  [screen,$("sub-screen"),$("new-screen")].forEach(function(el){
    navigationObserver.observe(el,{attributes:true,attributeFilter:["hidden"]});
  });
  more.setAttribute("aria-controls","session-menu");
  addEventListener("resize",closeNow);
})();

/* ── Zidos Pager Native 4-Step Interactive Spotlight Guide ── */
(function initPagerSpotlightGuide(){
  var anchorEl = document.getElementById("list-more") || document.getElementById("s-more");
  if (!anchorEl || document.querySelector(".pg-guide-layer")) return;
  var isRu = /^ru/i.test(document.documentElement.lang || "ru");

  var steps = isRu ? [
    { sel: '#list .card, #list .empty, #s-name, #list-more', tag: 'Шаг 1 / 4 · Сессии', h: 'Найдите сессию', p: 'Выберите сессию в списке, чтобы увидеть переписку и статус. Если список пуст, запустите сессию на подключённом компьютере.' },
    { sel: '.perm-card .q, #list .card.perm, #s-state, #list .card:has(.sc-wait), #list .card:has(.sc-ask), #list .card, #list .empty, #s-more, #list-more, #s-name', tag: 'Шаг 2 / 4 · Разрешения', h: 'Проверяйте запрос перед подтверждением', p: 'Запросы агента отмечены замком. Откройте сессию и изучите команду или правку перед выбором разрешения. Гайд ничего не одобряет.' },
    { sel: '#s-mic, #s-text, #list .card, #list-more', tag: 'Шаг 3 / 4 · Голос', h: 'Диктуйте в открытой сессии', p: 'Для диктовки разрешите доступ к микрофону. Проверьте текст перед отправкой. Во время гайда запись не начнётся.' },
    { sel: '#s-more, #list-more, #session-screen [data-back], #s-name', tag: 'Шаг 4 / 4 · Меню', h: 'Настройки и повтор гайда', p: 'Для повтора выберите «Гайд» в настройках ⋯ списка или сессии. В списке также доступны разрешения.' }
  ] : [
    { sel: '#list .card, #list .empty, #s-name, #list-more', tag: 'Step 1 / 4 · Sessions', h: 'Find a session', p: 'Choose a session to see its conversation and status. If the list is empty, start a session on your connected computer.' },
    { sel: '.perm-card .q, #list .card.perm, #s-state, #list .card:has(.sc-wait), #list .card:has(.sc-ask), #list .card, #list .empty, #s-more, #list-more, #s-name', tag: 'Step 2 / 4 · Permissions', h: 'Review before approving', p: 'A lock marks an agent permission request. Open the session and inspect the command or edit before deciding. This guide never approves requests.' },
    { sel: '#s-mic, #s-text, #list .card, #list-more', tag: 'Step 3 / 4 · Voice', h: 'Dictate inside an open session', p: 'Allow microphone access to dictate. Review the text before sending. The guide never starts recording.' },
    { sel: '#s-more, #list-more, #session-screen [data-back], #s-name', tag: 'Step 4 / 4 · Menu', h: 'Settings and guide replay', p: 'To replay, choose Guide in the list or session ⋯ settings. The list settings also contain permissions.' }
  ];

  var layer = document.createElement("div");
  layer.className = "pg-guide-layer";
  layer.hidden = true;
  layer.setAttribute("role", "dialog");
  layer.setAttribute("aria-modal", "false");
  layer.innerHTML = '<div class="pg-guide-spot"></div><div class="pg-guide-card"><div aria-live="polite" aria-atomic="true"><span class="pg-guide-tag"></span><h3 class="pg-guide-h"></h3><p class="pg-guide-p"></p></div><div class="pg-guide-acts"><button type="button" class="pg-guide-skip">'+(isRu?"Закрыть":"Close")+'</button><div class="pg-guide-nav"><button type="button" class="pg-guide-prev">'+(isRu?"Назад":"Back")+'</button><button type="button" class="pg-guide-next">'+(isRu?"Дальше":"Next")+'</button></div></div></div>';
  document.body.appendChild(layer);
  const guideStyle = document.createElement('style');
  guideStyle.textContent = `
    .pg-guide-layer .pg-guide-card{padding:16px;border-radius:16px;font-family:var(--font,inherit);box-shadow:0 8px 24px rgb(0 0 0/.18)}
    .pg-guide-layer .pg-guide-tag{padding:0;border-radius:0;background:none;color:var(--muted,var(--ink));font-size:14px;line-height:20px;font-weight:400;margin-bottom:8px}
    .pg-guide-layer .pg-guide-h{font-size:21px;line-height:27px;font-weight:600;margin:0 0 12px}
    .pg-guide-layer .pg-guide-p{font-size:15px;line-height:21px;opacity:1;margin:0 0 16px}
    .pg-guide-p>span,.pg-guide-p>code{display:block;margin-top:8px}
    .pg-guide-p>.pg-guide-context{font-size:14px;line-height:20px;color:var(--muted,var(--ink))}
    .in-tg .pg-guide-layer .pg-guide-tag,.in-tg .pg-guide-p>.pg-guide-context{color:var(--ink)}
    .pg-guide-p>code{font:15px/21px ui-monospace,SFMono-Regular,Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;border-radius:6px;background:var(--soft);color:var(--ink)}
    .pg-guide-layer .pg-guide-card button{min-width:44px;min-height:44px;height:auto;padding:10px 12px;border:0;border-radius:10px;font-family:inherit;font-size:15px;line-height:21px;font-weight:500;background:transparent;color:var(--ink);transition:background-color 150ms var(--m-fade,ease-out)}
    .pg-guide-layer .pg-guide-card .pg-guide-next{background:var(--action,var(--ink));color:var(--action-ink,var(--panel))}
    @media (hover:hover){
      .pg-guide-layer .pg-guide-card button:hover{background:color-mix(in srgb,var(--ink) 8%,transparent)}
      .pg-guide-layer .pg-guide-card .pg-guide-next:hover{background:color-mix(in srgb,var(--action,var(--ink)) 86%,var(--action-ink,var(--panel)))}
    }
    .pg-guide-layer .pg-guide-card button:active{background:color-mix(in srgb,var(--ink) 22%,transparent)}
    .pg-guide-layer .pg-guide-card .pg-guide-next:active{background:color-mix(in srgb,var(--action,var(--ink)) 72%,var(--action-ink,var(--panel)))}
    .pg-guide-layer .pg-guide-spot{border-color:var(--ink)}
    .pg-guide-layer .pg-guide-card button:focus-visible{outline:3px solid var(--ink);outline-offset:3px}
    .pg-guide-layer .pg-guide-card button:focus:not(:focus-visible){outline:none}
  `;
  layer.appendChild(guideStyle);

  var idx = 0;
  function paint(){
    if (layer.hidden || layer.hasAttribute('data-closing')) return;
    var st = steps[idx];
    layer.querySelector(".pg-guide-prev").hidden = idx === 0;
    layer.querySelector(".pg-guide-next").textContent = idx === steps.length - 1 ? (isRu ? "Готово" : "Done") : (isRu ? "Дальше" : "Next");
    // On phones the session covers the list without removing its layout boxes.
    const session = document.getElementById('session-screen');
    const covered = session && session.getBoundingClientRect().width >= innerWidth;
    const permission = session && !session.hidden && session.querySelector('#s-question .perm-card');
    const currentCard = document.querySelector('#list .card.cur[data-id]');
    const currentId = currentCard ? currentCard.dataset.id : session?.dataset.loId || new URLSearchParams(location.hash.slice(1)).get('s');
    const currentPermission = permission && currentId && permission.dataset.session === currentId;
    const pill = idx === 1 && currentPermission && document.querySelector('.lab-ask-root[data-state="pill"] .lab-ask-pill');
    const t = [pill, ...st.sel.split(',').flatMap(selector => [...document.querySelectorAll(selector.trim())])]
      .find(el => el && (!covered || session.contains(el) || el === pill) && el.offsetWidth && el.offsetHeight && getComputedStyle(el).visibility !== 'hidden');
    if (!t) { closeG(); return; }
    let heading = st.h, description = st.p;
    if (t.id === 's-name' && idx === 0) {
      description = isRu
        ? 'Вверху показаны название и статус открытой сессии. Вернитесь к списку, чтобы выбрать другую.'
        : 'The title and status identify your current session. Return to the list to choose another one.';
    }
    if (idx === 1 && t !== pill && !t.matches('.perm-card .q, #list .card.perm')) {
      heading = isRu ? 'Нет запроса на разрешение' : 'No pending request here';
      description = isRu
        ? 'Когда агент запросит разрешение, проверьте команду и файлы перед ответом. Гайд ничего не одобряет.'
        : 'When the agent asks for permission, review the command and files before replying. This guide never approves requests.';
      if (t.matches('#list .card')) description = isRu
        ? 'Откройте сессию, чтобы проверить её состояние и переписку. Если появится запрос разрешения, изучите команду и файлы перед ответом.'
        : 'Open the session to check its status and conversation. If a permission request appears, review the command and files before replying.';
      if (t.matches('#list .empty:not(.err)')) description = isRu
        ? 'В текущем списке нет сессий. Перейдите на другую вкладку или запустите сессию на компьютере. Запрос появится в чате.'
        : 'There are no sessions in this list. Choose another tab or start a session on your connected computer. Permission requests can be reviewed inside a session.';
    }
    let parts = [['span', '', description]];
    if (t === pill) {
      const read = selector => permission.querySelector(selector)?.textContent || '';
      const command = read('.lab-perm-body'), path = read('.lab-perm-path');
      heading = (isRu ? 'Запрос на ' : 'Request for ') + read('.q');
      parts = [
        ['span', 'pg-guide-context', [document.getElementById('s-name')?.textContent, document.getElementById('s-state')?.textContent].filter(Boolean).join(' · ')],
        ['span', '', read('.lab-perm-summary')],
        ['code', '', command],
        ['code', '', path && !command.includes(path) ? path : ''],
        ['span', '', read('.lab-perm-note')],
        ['span', '', read('.lab-perm-question')],
        ['span', 'pg-guide-context', isRu ? 'Гайд не отправляет ответ.' : 'This guide never sends a reply.']
      ].filter(part => part[2]);
    }
    for (const [key, text] of Object.entries({ tag: st.tag, h: heading })) {
      const el = layer.querySelector('.pg-guide-' + key);
      if (el.textContent !== text) el.textContent = text;
    }
    const copy = layer.querySelector('.pg-guide-p');
    if (copy.textContent !== parts.map(part => part[2]).join('\n')) {
      copy.replaceChildren();
      parts.forEach(([tag, className, text], i) => {
        if (i) copy.appendChild(document.createTextNode('\n'));
        const node = document.createElement(tag); node.className = className; node.textContent = text; copy.appendChild(node);
      });
    }
    // The entire empty state includes a launch button and can fill a landscape WebView.
    positionGuide(t.matches('#list .empty') ? t.querySelector('.et') || t : t);
    setGuideInert(true);
  }
  let guideTarget = null;
  let guideOpener = null;
  let deferredStep = null;
  let guideInertEls = [];
  let guideCloseTimer = 0;
  function setGuideInert(on) {
    for (const el of guideInertEls) {
      if (el.isConnected) el.inert = false;
    }
    guideInertEls = [];
    if (!on) return;
    const session = document.getElementById('session-screen');
    const keepSession = session && !session.hidden && guideTarget && session.contains(guideTarget);
    document.querySelectorAll('body > main, #fab, #lab-fcap, .lbar, .pane-empty').forEach(el => {
      if (el === layer || (keepSession && el === session) || el.inert) return;
      el.inert = true;
      guideInertEls.push(el);
    });
  }
  function nativeDialogOpen() {
    return [...document.querySelectorAll('[role="dialog"]')].some(el => el !== layer && !el.closest('.lab-ask-root:not([data-state="open"])') && el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0);
  }
  const blockers = Array.from({ length: 4 }, () => {
    const el = document.createElement('div');
    el.style.cssText = 'position:fixed;pointer-events:auto';
    layer.prepend(el);
    return el;
  });
  function positionGuide(target) {
    if (guideTarget !== target) target.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
    guideTarget = target;
    const r = target.getBoundingClientRect();
    const spot = layer.querySelector('.pg-guide-spot');
    const card = layer.querySelector('.pg-guide-card');
    const x = Math.max(6, r.left - 4), y = Math.max(6, r.top - 4);
    const right = Math.min(innerWidth - 6, r.right + 4), bottom = Math.min(innerHeight - 6, r.bottom + 4);
    Object.assign(spot.style, { left: x + 'px', top: y + 'px', width: (right - x) + 'px', height: (bottom - y) + 'px' });
    [[0, 0, innerWidth, y], [0, y, x, bottom - y], [right, y, innerWidth - right, bottom - y], [0, bottom, innerWidth, innerHeight - bottom]].forEach(([left, top, width, height], i) => {
      Object.assign(blockers[i].style, { left: left + 'px', top: top + 'px', width: width + 'px', height: height + 'px' });
    });
    card.style.overflowWrap = 'anywhere';
    card.style.width = Math.min(388, innerWidth - 32) + 'px';
    card.style.left = Math.max(16, Math.min(x, innerWidth - card.offsetWidth - 16)) + 'px';
    card.style.right = 'auto'; card.style.bottom = 'auto';
    const above = y - 24, below = innerHeight - bottom - 24;
    card.style.maxHeight = Math.max(100, Math.max(above, below)) + 'px';
    card.style.top = (below >= card.offsetHeight || below >= above ? bottom + 12 : y - card.offsetHeight - 12) + 'px';
  }
  layer.querySelector('.pg-guide-h').id = 'pg-guide-title';
  layer.setAttribute('aria-labelledby', 'pg-guide-title');
  addEventListener('scroll', paint, true);
  addEventListener('resize', () => {
    paint();
    if (layer.contains(document.activeElement)) document.activeElement.scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'});
  });
  // A highlighted action remains explanatory while the guide is open.
  for (const event of ['pointerdown', 'click']) addEventListener(event, e => {
    if (!layer.hidden && !layer.hasAttribute('data-closing') && e.target.closest('#s-send, #s-mic, .lo-mic, [data-a="perm"], .lab-ask-opt')) {
      e.preventDefault(); e.stopImmediatePropagation();
    }
  }, true);
  addEventListener('keydown', (e) => {
    if (layer.hidden || layer.hasAttribute('data-closing')) return;
    // The session has a document-wide submit shortcut, even when focus is on Next.
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault(); e.stopImmediatePropagation(); return;
    }
    if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); closeG(); }
    else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
      if (/INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
      e.preventDefault(); layer.querySelector(e.key === 'ArrowRight' ? '.pg-guide-next' : '.pg-guide-prev').click();
    } else if (e.key === 'Tab') {
      const controls = [...layer.querySelectorAll('button')].filter(b => !b.hidden);
      const current = controls.indexOf(document.activeElement);
      e.preventDefault(); controls[current < 0 ? (e.shiftKey ? controls.length - 1 : 0) : (current + (e.shiftKey ? -1 : 1) + controls.length) % controls.length].focus();
    }
  }, true);
  function hideGuideNow(){
    clearTimeout(guideCloseTimer); guideCloseTimer = 0;
    layer.removeAttribute('data-closing');
    layer.hidden = true;
    guideTarget = null;
    setGuideInert(false);
  }
  function openG(n){
    if (!document.documentElement.hasAttribute("data-voice")) return;
    if (nativeDialogOpen() || document.documentElement.matches('.lo-on:not(.lo-rest)')) { deferredStep = n; return; }
    deferredStep = null; offered = true; idx = Math.max(0, Math.min(steps.length - 1, Number(n) || 0));
    const wasClosing = layer.hasAttribute('data-closing');
    clearTimeout(guideCloseTimer); guideCloseTimer = 0;
    if (wasClosing) layer.removeAttribute('data-closing');
    if (layer.hidden || wasClosing) guideOpener = document.activeElement;
    layer.hidden = false;
    try { localStorage.setItem('zidos_pager_guide_v1', '1'); } catch {}
    paint();
    layer.querySelector('.pg-guide-next').focus({preventScroll:true});
    setTimeout(() => { paint(); if (!layer.hidden && !layer.hasAttribute('data-closing')) layer.querySelector('.pg-guide-next').scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'}); }, 50);
  }
  function closeG(){
    if (layer.hidden || layer.hasAttribute('data-closing')) return;
    clearTimeout(guideCloseTimer); guideCloseTimer = 0;
    setGuideInert(false);
    const session = document.getElementById('session-screen');
    const inSession = session && !session.hidden;
    const fallback = inSession ? document.getElementById('s-more') : anchorEl;
    const opener = guideOpener && guideOpener.isConnected && guideOpener.matches('a,button,input,textarea,select,[tabindex]') && guideOpener.offsetWidth && guideOpener.offsetHeight && getComputedStyle(guideOpener).visibility !== 'hidden' && !(guideOpener === anchorEl && inSession) ? guideOpener : fallback;
    if (opener) opener.focus({preventScroll:true});
    try { localStorage.setItem("zidos_pager_guide_v1", "1"); } catch(e){}
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
      layer.hidden = true;
      return;
    }
    layer.setAttribute('data-closing', '');
    const finish = () => {
      clearTimeout(guideCloseTimer); guideCloseTimer = 0;
      if (!layer.hasAttribute('data-closing')) return;
      layer.removeAttribute('data-closing');
      layer.hidden = true;
    };
    layer.addEventListener('transitionend', e => {
      if (e.target === layer && e.propertyName === 'opacity') finish();
    }, { once: true });
    guideCloseTimer = setTimeout(finish, 220);
  }

  document.addEventListener("pager:guide", function(){ openG(0); });
  layer.querySelector(".pg-guide-skip").addEventListener("click", closeG);
  layer.querySelector(".pg-guide-prev").addEventListener("click", function(){ openG(idx - 1); });
  layer.querySelector(".pg-guide-next").addEventListener("click", function(){ if (idx >= steps.length - 1) closeG(); else openG(idx + 1); });

  var q = new URLSearchParams(location.search), offered = false;
  function offerGuide(){
    var ready = document.documentElement.hasAttribute('data-voice');
    if (!ready || offered || nativeDialogOpen()) return;
    offered = true;
    var seen = false;
    try { seen = localStorage.getItem('zidos_pager_guide_v1') === '1'; } catch(e){}
    if (q.get('guide') === '1' || (!seen && q.get('noguide') !== '1')) openG(Number(q.get('step') || 0));
  }
  // Opening the session translates its children without scrolling or resizing them.
  new MutationObserver(function(){
    if (document.documentElement.matches('.lo-on:not(.lo-rest)')) {
      if (!layer.hidden) { deferredStep = idx; hideGuideNow(); }
      return;
    }
    if (deferredStep !== null) openG(deferredStep);
    else offerGuide();
    if (!layer.hidden) requestAnimationFrame(paint);
  }).observe(document.documentElement, {attributes:true, attributeFilter:['data-voice','lang','class']});
  new MutationObserver(function(){if (!layer.hidden) requestAnimationFrame(paint);}).observe(document.getElementById('session-screen'), {attributes:true, attributeFilter:['hidden']});
  new MutationObserver(function(records){
    if (records.every(record => layer.contains(record.target))) return;
    if (nativeDialogOpen()) {
      // Let pending questions keep their controls and focus until the user finishes.
      if (!layer.hidden) { deferredStep = idx; hideGuideNow(); }
    } else if (deferredStep !== null) openG(deferredStep);
    else if (!offered) offerGuide();
    if (!layer.hidden) requestAnimationFrame(paint);
  }).observe(document.body, {childList:true, subtree:true, characterData:true, attributes:true, attributeFilter:['hidden','class','style','data-state','data-perm','data-session','data-id']});
  offerGuide();
})();
