import {camera, waitingDirector} from "./motion.js";
import {catFrame, petFrame, gestureKey} from "./characters.js";
import spriteUrl from "./run.png";

export function mount(canvas,options){
 const ctx=canvas.getContext("2d");
 if(!ctx)throw Error("Canvas");
 const reduced=matchMedia("(prefers-reduced-motion: reduce)");
 let W,H,F,catX,dist=0,motion=null,gestureKeyId="",gesture=null,night=options.dark;
 let paused=false,visible=true,destroyed=false,frame=0,last=0,t=0;
 const pickMotion=waitingDirector(options.skin);
 /** @type {Array<{c:HTMLCanvasElement,bottom?:number,head?:number}>} */
 const frames=Array.from({length:8},(_,i)=>petFrame(options.skin,i));
 const sprite=new Image();
 if(options.skin===0||options.skin===2){
   sprite.onload=()=>{
     if(destroyed||sprite.naturalWidth<438*8||sprite.naturalHeight<439)return;
     try{frames.splice(0,8,...frames.map((_,i)=>catFrame(sprite,options.skin,i)));refresh()}catch{}
   };
   sprite.src=spriteUrl;
 }
 function drawRunner(idle,mode,step){
   const pose=step?.pose??(step?.air?(step.second?5:2):Math.floor(t*8)%8);
   const f=frames[pose], y=F-Math.round(step?.height||0);
   if(f.bottom==null)ctx.drawImage(f.c,catX-28,y-44);
   else ctx.drawImage(f.c,catX-28,y-Math.round((f.bottom+1)*56/439),56,56)
 }
function rect(x,y,w,h,col,g=ctx){g.fillStyle=col;g.fillRect(Math.round(x),Math.round(y),w,h)}
function pixels(g,x,y,rows,palette,s=1){
 rows.forEach((r,j)=>[...r].forEach((v,i)=>{if(palette[v])rect(x+i*s,y+j*s,Math.round((i+1)*s)-Math.round(i*s),Math.round((j+1)*s)-Math.round(j*s),palette[v],g)}))
}
const mod=(a,b)=>(a%b+b)%b;
// The landscape fades into the surrounding progress panel. No stage objects
// are drawn here, even when a boss practice session was previously selected.
// Loading-only props, in the same logical pixels as the running frames.
// All trajectories enter and leave the scene before the 10 s slot ends.
function rarePose(step){
 const a=step.age,k=step.kind;
 const x=catX,range=W*.55+42;
 const ramp=n=>Math.max(0,Math.min(1,n));
 const ink='#472c2b',tape='#ffeab2';
 const shift=(ramp(1-a/.68)**2-ramp((a-1.72)/.68)**2)*range;
 const bx=Math.round(x+shift);
 const box=k==='box',inside=box&&a>=.53&&a<1.84;
 if(box){
   rect(bx-23,F-20,46,19,ink);rect(bx-22,F-19,44,16,'#8b5b3e');
   rect(bx-23,F-24,46,6,ink);rect(bx-22,F-23,44,4,'#dd9c52')
 }
 if(k==='cable'){
   const port=Math.round(x+(1.17-a)*Math.max(112,range/1.1));
   const blue='#1576cc';
   for(let i=-32;i<=32;i++){
     const h=Math.round(7*(1-(i/32)**2));
     rect(port+i,F-h-3,1,3,'#16457e');rect(port+i,F-h-3,1,1,'#64dbff')
   }
   for(const d of [-1,1]){
     const px=port+32*d-(d<0?11:0);
     rect(px,F-7,12,7,'#16365c');rect(px+1,F-6,10,5,'#e5fcff');
     rect(px+3,F-8,6,2,blue);
     for(let j=0;j<3;j++)rect(px+(d<0?1:6)+2*j,F-5,1,3,'#dd9035')
   }
 }
 drawRunner(true,'idle',step);
 if(box){
   rect(bx-23,F-18,46,18,ink);
   rect(bx-22,F-17,44,16,'#d79250');
   rect(bx-21,F-15,42,13,'#efb66a');rect(bx-4,F-17,8,16,tape);
   for(const n of [-1,1]){
     const dx=bx+(n<0?-28:2);
     rect(dx,F-19,26,6,ink);rect(dx+1,F-18,24,4,'#ffcf83')
   }
   rect(bx+8,F-11,10,7,'#fff1cc');
   for(const j of [9,11,12,15])rect(bx+j,F-10,1,4,'#825835');
   if(inside)for(const d of [-1,1]){
     const sx=bx+d*7;
     rect(sx-3,F-19,7,5,ink);rect(sx-2,F-18,5,3,'#fffbee')
   }
   return
 }
 if(k==='yarn'){
   const u=ramp(a/2.4);
   const px=x+37+range*((1-ramp(a/.48))**2+ramp((a-1.72)/.68)**2)+Math.round(6*Math.cos(a*7));
   const py=F-8-7*Math.abs(Math.sin(u*Math.PI*6));
   for(let i=0;i<18;i++)rect(px-i-3,F-2-Math.sin(i*.4+a*8)*1.3,1,1,'#bb456b');
   pixels(ctx,Math.round(px)-7,Math.round(py)-7,['..aaa..','.abcca.','abccaba','accabba','acabbca','.abbca.','..aaa..'],{a:'#8c3156',b:'#ff799b',c:'#ffbdd1'},2);
   for(let j=-1;j<=1;j++)rect(px+4*Math.cos(a*12+j),py+4*Math.sin(a*12+j),2,2,'#fff2ed');
   return
 }
 if(k==='ball'||k==='carrot'){
   const loose=ramp((.62-a)/.62)**2+ramp((a-1.78)/.62)**2;
   const head=frames[step.pose??Math.floor(t*8)%8]?.head??-16;
   const px=Math.round(x+18+loose*range);
   const py=Math.round(F+head+4-step.height+loose*5);
   if(k==='ball'){
     pixels(ctx,px-5,py-5,['...aaa...','.aabbbaa.','.accccca.','accddddca','acdddddda','addddddda','.addddda.','.aadddaa.','...aaa...'],{a:'#802c38',b:'#ff97a0',c:'#ffedc8',d:'#f54b4f'});
   }else{
     pixels(ctx,px-3,py-4,['.........g..g..','.........gggg..','........gllgggg','.aaaaaaagllgg..','ahhhhooaggg.g..','.aoooooad......','..aaooa........','....aa.........'],{a:'#8e421d',o:'#ff8324',h:'#ffd374',g:'#245f35',l:'#6fc64e',d:'#5a822f'})
   }
 }
}
function loadingScene(){
 const bg=ctx.createLinearGradient(0,0,0,F);
 bg.addColorStop(0,night?'#15253a':'#ffffff');
 bg.addColorStop(1,night?'#203f5c':'#e3f4fb');
 ctx.fillStyle=bg;ctx.fillRect(0,0,W,H);
 for(let layer=0;layer<2;layer++){
  const step=layer?24:16,scroll=Math.floor(dist*(layer ? .16 : .055));
  const tint=night?(layer?'#2d516c':'#28475f'):(layer?'#c6e4f1':'#d9edf7');
  for(let i=Math.floor(scroll/step)-1;i*step<scroll+W;i++){
    const n=Math.abs(Math.round(Math.sin(i*37+layer*11)*4731));
    const x=i*step-scroll,h=layer?5+n%20:13+n%28,w=step-2-n%5;
    rect(x,F-h,w,h,tint);
    if(n%3===0)rect(x+3,F-h-3,w-7,3,tint);
    if(n%7===1)rect(x+3,F-h-7,1,7,tint);
    if(!layer)continue;
    for(let j=4;j<h-1;j+=5)for(let u=3;u<w-2;u+=5)
      if((n+j+u)%4)rect(x+u,F-h+j,2,2,night?'#436580':'#e5f4fa')
  }
 }
 rect(0,F,W,12,night?'#1d3751':'#dbedf5');
 rect(0,F,W,1,night?'#6197ac':'#9ec7db');
 for(let i=-mod(Math.floor(dist),32);i<W;i+=32)rect(i,F+4,9,1,night?'#405d77':'#bddde9');
 const step=reduced.matches?null:motion;
 const radius=Math.round(16-(step?.height??0)*.115);
 rect(catX-radius,F,2*radius,1,night?'#6593aa':'#80afc7');
 if(step&&step.rare)rarePose(step);
 else if(step?.pose===-1){
   // Draw at 16 key frames per second, reusing the sprite between ticks.
   const frameNo=Math.floor(step.age*16),key=step.kind+frameNo;
   if(key!==gestureKeyId){
     gestureKeyId=key;
     gesture=petFrame(options.skin??0,0,false,gestureKey(step.kind,frameNo/16))
   }
   ctx.drawImage(gesture.c,catX-28,F-56)
 }else drawRunner(true,'idle',step)
}

 function tick(ms){
   frame=0;
   if(destroyed||document.hidden||paused||!visible)return;
   try{
     if(!last||ms-last>=49){
       const b=canvas.getBoundingClientRect();
       if(!b.width||!b.height)return;
       const view=camera(b.width,b.height,true);
       if(W!==view.w||H!==view.h){
         W=canvas.width=view.w;H=canvas.height=view.h;catX=view.playerX;F=H-12;ctx.imageSmoothingEnabled=false
       }
       const dt=!last||reduced.matches?0:Math.min(.15,(ms-last)/1000);
       last=ms;t+=dt;motion=pickMotion(t,reduced.matches);dist+=dt*62*(motion?.pace??1);
       loadingScene()
     }
     if(!reduced.matches)frame=requestAnimationFrame(tick)
   }catch{options.onError()}
 }
 function refresh(){
   cancelAnimationFrame(frame);last=0;
   if(!destroyed)frame=requestAnimationFrame(tick)
 }
 const view=new IntersectionObserver(([entry])=>{visible=entry.isIntersecting; refresh()});
 const size=new ResizeObserver(refresh);
 view.observe(canvas);size.observe(canvas);
 document.addEventListener('visibilitychange',refresh);
 reduced.addEventListener('change',refresh);
 refresh();
 return {
  setDark(value){night=value;refresh()},
  pause(value){paused=value;refresh()},
  destroy(){destroyed=true;cancelAnimationFrame(frame);view.disconnect();size.disconnect();sprite.onload=null;
    document.removeEventListener('visibilitychange',refresh); reduced.removeEventListener('change',refresh)}
 }
}
