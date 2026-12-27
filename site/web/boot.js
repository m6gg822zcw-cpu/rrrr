/* Drawn and animated in the page. Only the existing CG backdrop is reused. */
(() => {
  'use strict';
  const view = document.getElementById('dawn');
  const stage = document.getElementById('yd-stage');
  const skip = document.getElementById('yd-skip');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const sky = view.querySelector('.yd-night');
  const portrait = document.querySelector('.scene img').cloneNode();
  portrait.removeAttribute('fetchpriority');
  sky.append(portrait);
  const dust = view.querySelector('.yd-dust');
  for (let n=0; n<28; n++) dust.append(document.createElement(n%5===0 ? 'b':'i'));
  let start, done=false, timer, fallback, fade, longWait, replay=false, playing=false;
  const text = s => { if (playing && !done) stage.textContent=s; };
  function dismiss(instant) {
    if (!playing) return;
    playing=false;
    [timer, fallback, longWait, fade].forEach(clearTimeout);
    const shell=document.querySelector('.shell');
    if (shell) shell.inert=false;
    document.body.classList.remove('yd-wait');
    view.classList.add('yd-fade');
    const hide=()=>{view.hidden=true;};
    if (instant || reduce.matches) hide();
    else fade = setTimeout(hide,430);
  }
  function finish(status, sample=false, failed=false) {
    if (done || !playing || (replay && !sample)) return;
    text(status); done=true;
    clearTimeout(longWait);
    view.classList.add('yd-ready');
    skip.hidden=reduce.matches || failed;
    const duration = reduce.matches || failed ? 0 : sample ? 3250 : 1550;
    timer=setTimeout(()=>dismiss(failed), Math.max(0,duration-(performance.now()-start)));
  }
  function begin(again=false) {
    [timer, fallback, longWait, fade].forEach(clearTimeout);
    playing=true; done=false; replay=again; start=performance.now();
    skip.hidden=true;
    stage.textContent='正在打开云渡';
    view.classList.remove('yd-fade','yd-ready');
    view.hidden=false;
    document.body.classList.add('yd-wait');
    const shell=document.querySelector('.shell');
    if (shell) shell.inert=true;
    longWait=setTimeout(()=>text('仍在连接，请稍候'),4300);
    fallback=setTimeout(()=>dismiss(true),18500);
    if (again) finish('月下行舟',true);
  }
  skip.addEventListener('click',()=>dismiss(false));
  window.addEventListener('pagehide',()=>dismiss(true));
  window.addEventListener('keydown',e=>{if (playing && done && e.key==='Escape') dismiss(false);});
  window.YunduBoot=Object.freeze({text,finish,replay:()=>begin(true),init(){
    if (playing) document.querySelector('.shell').inert=true;
  }});
  begin();
})();
