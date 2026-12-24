import { camera } from "./motion.js";
import { clearStatus, protectedLife, renderClock, coursePicker, canRally, needsDouble, lateBoost, bossInterval, bossRate, aimHeight, launcher, courseSpeed, gearTypes, FINALE_SECONDS, newRun, jump, advance, finish, multiplier, stageNames, levels, awards, isThreat, warning, eta, isOverhead } from './engine.js';
import { entryName } from './scores.js';
import {catFrame,petFrame,rankingFace,characterNames} from "./characters.js";
import markup from "./view.html";
import css from "./styles.css.txt";
import spriteUrl from "./run.png";

export function mountRunner(host, options) {
const root=host.shadowRoot || host.attachShadow({mode:'open'});
root.innerHTML='<style>'+css+'</style>'+markup;
const state=newRun(options.settings);
let paused=false,reported=false;
const waiting=false;
const inner=root.querySelector('.inner');
inner.classList.toggle('waiting',waiting);
inner.classList.toggle('night',!!options.dark);
let guide=options.guide==='text'||options.guide==='icon'?options.guide:'off';
const settings=state.config;
let player=options.player||'Player 1';
const nextCourse=coursePicker();
const letter=n=>'ABC'[n-1];
let W,H,F,catX,dist=0,t=0,strideClock=0,frame=0,prev=0,destroyed=false,best=0;
let visible=true,pendingStart=false,previewing=false,ideaAge=null;
const hasIdea=!!options.courseIdea&&(settings.practice===2||settings.practice===3);


const reduced=matchMedia('(prefers-reduced-motion: reduce)');
const number=n=>String(n).padStart(5,'0');
const $=id=>root.getElementById(id), game=$('game'),world=$('world'),ctx=game.getContext('2d');
const sprite=new Image(), frames=[];
let pet=options.skin===1||options.skin===3;
function fallbackFrames(){
 pet=true;
 for(let i=0;i<8;i++)frames.push(petFrame(options.skin??0,i));
 frames.push(petFrame(options.skin??0,0,true))
}
if(pet)fallbackFrames();
else {
 const ready=()=>{
   if(pendingStart){pendingStart=false;action()}
   schedule()
 };
 sprite.onload=()=>{
   try{
     if(sprite.naturalWidth<438*8||sprite.naturalHeight<439)throw Error('Invalid sprite');
     frames.push(...Array.from({length:8},(_,i)=>catFrame(sprite,options.skin,i)))
   }catch{fallbackFrames()}
   ready()
 };
 sprite.onerror=()=>{fallbackFrames();ready()};
 sprite.src=spriteUrl
}
let night=!!options.dark;
function title(){
 const font={P:[30,17,17,30,16,16,16],A:[14,17,17,31,17,17,17],C:[15,16,16,16,16,16,15],K:[17,18,20,24,20,18,17],E:[31,16,16,30,16,16,31],T:[31,4,4,4,4,4,4],R:[30,17,17,30,20,18,17],U:[17,17,17,17,17,17,14],N:[17,25,25,21,19,19,17]};
 const t=$('title').getContext('2d');t.clearRect(0,0,92,10);t.fillStyle=night||state.stage>0?'white':'#123754';
 [...'PACKET RUNNER'].forEach((ch,i)=>font[ch]?.forEach((row,y)=>{for(let x=0;x<5;x++)if(row&(16>>x))t.fillRect(i*7+x,y+1,1,1)}));
}
title();
function rect(x,y,w,h,col,g=ctx){g.fillStyle=col;g.fillRect(Math.round(x),Math.round(y),w,h)}
function pixels(g,x,y,rows,palette,s=1){
 rows.forEach((r,j)=>[...r].forEach((v,i)=>{if(palette[v])rect(x+i*s,y+j*s,Math.round((i+1)*s)-Math.round(i*s),Math.round((j+1)*s)-Math.round(j*s),palette[v],g)}))
}
function mail(g,x,y,s=1,upper=false){
 pixels(g,x,y,['.aaaaaaaaaaaa.','abbbbbbbbbbbba','aabccccccccbaa','adaabccccbaada','adddaabbaaddda','adccaaaaaaccda','adcaaccccaacda','adaaccccccaada','aaddddddddddaa','.aaaaaaaaaaaa.'],upper?{a:'#072541',b:'#eeffff',c:'#68faff',d:'#16b3e2'}:{a:'#673b19',b:'#fff9c0',c:'#ffdc4b',d:'#ffad22'},s)
}
function brick(g,x,y,s=1){
 pixels(g,x,y,['.aaaaaaaaaa.','abbbbbcbbbba','adddddcdddda','aeeeeeceeeea','acccccccccca','abbcbbbbcbba','addcddddcdda','aeceeeeeceea','acccccccccca','abbbbbcbbbba','adddddcdddda','aaaaaaaaaaaa'],{a:'#642e34',b:'#ff9a6a',c:'#87363a',d:'#f25c42',e:'#cf3734'},s)
}
mail($('packet').getContext('2d'),0,1,2);brick($('wall').getContext('2d'),0,0,2);
function cloud(x,y,hue){
 const line=(a,b,w,h)=>rect(x+a,y+b,w,h,hue);
 line(0,12,54,4);line(4,9,45,4);line(9,6,12,3);line(16,3,20,8);line(20,0,12,3);line(34,6,9,4);line(-6,15,5,1);line(55,14,6,2)
}
const mod=(a,b)=>(a%b+b)%b;
// Backgrounds share the ground, camera and logical scale with the city.
function gradient(a,b,c) {
 const g=ctx.createLinearGradient(0,0,0,F);g.addColorStop(0,a);g.addColorStop(.68,b);g.addColorStop(1,c);
 ctx.fillStyle=g;ctx.fillRect(0,0,W,F)
}
function racks(){
 gradient('#0b203d','#195674','#339caa');
 for(let i=-mod(dist*.08,56);i<W;i+=56){
  rect(i,0,4,F,'#09203e55');rect(i+5,29,39,2,'#3e7789');rect(i+6,30,36,1,'#7ad6ef');
  rect(i+19,31,7,F-31,'#669db92b')
 }
 for(let x=-mod(dist*.22,54);x<W;x+=54){
  rect(x,F-105,48,105,'#143452');rect(x+2,F-103,43,103,'#25526b');
  rect(x+7,F-111,4,6,'#132e50');rect(x+9,F-113,30,3,'#132e50');rect(x+36,F-111,3,7,'#132e50');
  for(let j=0;j<10;j++){
   const y=F-100+j*10;
   rect(x+4,y,39,9,'#0d2845');rect(x+6,y+1,35,1,'#1c415f');
   for(let q=0;q<7;q++)rect(x+7+3*q,y+3,2,4,'#29506b');
   for(let q=0;q<3;q++)rect(x+31+q*3,y+4,2,2,Math.sin(t*3+x*.05+j*3+q)>.25?(q?'#4acdc8':'#f5ae5d'):'#225374')
  }
 }
 rect(0,F-8,W,8,'#0b2945');rect(0,F-6,W,1,'#298ba6');
}
function sea(){
 gradient('#063456','#09849a','#034560');
 for(let i=0;i<10;i++){
  const x=mod(i*68-dist*.05,W+100);
  for(let y=0;y<F;y+=3)rect(x-y*.41,y,9+y*.08,3,'#6cead916');
 }
 for(let i=0;i<28;i++){
  const x=mod(73*i-dist*.13+Math.sin(i+t)*5,W),y=F-mod(i*37+t*9,F);
  rect(x,y,2,1,'#7bf9ff8c');rect(x+2,y+1,1,2,'#7bf9ff6c')
 }
 for(let i=0;i<7;i++){
  const x=mod(i*119-dist*.19-t*8,W+40)-20,y=F*.32+mod(i*53,57)+Math.sin(i+t*2)*2;
  pixels(ctx,x,y,['..aaa...a','.aaaaa.aa','abaaacaaa','.aaaaa.aa','..aaa...a'],{a:'#094861',b:'#86dbe5',c:'#326d89'},i%2?1:1.5)
 }
 for(let j=0;j<2;j++){
  for(let x=0;x<W;x+=2){
   const u=(x+dist*(.12+.08*j)),h=17-j*7+6*Math.sin(u/28)+4*Math.sin(u/9);
   rect(x,F-h,2,Math.ceil(h),j?'#082f48':'#075270')
  }
 }
 for(let x=-mod(dist*.29,57);x<W;x+=57)for(let j=0;j<5;j++){
  const h=12+Math.sin(x*.005+2*j)*9;
  rect(x+4*j,F-h-6,3,h+6,'#0c5e6c');rect(x+4*j+1,F-h-10,3,8,'#249087')
 }
 for(let x=0;x<W;x++){
  const y=F-8+Math.sin((dist*.5+x)/24)*4;
  rect(x,y,1,6,'#071e3a');rect(x,y+2,1,2,mod(x+dist*.5,48)>40?'#92edff':'#2975a4')
 }
}
function skyWorld(boss,pose){
 gradient(boss?'#220f3c':'#362267',boss?'#7b2759':'#865fbf',boss?'#fc704b':'#ffb4a4');
 for(let i=0;i<45;i++){
  const x=mod(i*71-dist*.04,W),y=mod(i*19,F*.76);
  rect(x,y,1,1,'#ffefd9');if(i%8===1){rect(x-1,y,3,1,'#ffefd9');rect(x,y-1,1,3,'#ffefd9')}
 }
 const cx=W*.73, cy=F*.58;
 for(let y=-31;y<=31;y++){
  const w=Math.round(Math.sqrt(970-y*y));
  if(y<0||y%5!==0)rect(cx-w,cy+y,w*2,1,boss?'#ff7546':y<0?'#ffefb7':'#ffce9d');
 }
 for(let layer=0;layer<3;layer++){
  for(let i=0;i<W/47+3;i++){
   const x=mod(47*i-dist*(.09+layer*.08),47*(Math.ceil(W/47)+3))-73;
   const y=F-42+layer*19+8*Math.sin(41*i);
   const c=(boss?['#9c4767','#722f5d','#412045']:['#e1bdf1','#b384d2','#80569c'])[layer];
   cloud(x,y,c);rect(x,y+15,54,50,c)
  }
 }
 if(boss){
   if(state.mode==='won')shutdown(pose);
   else hacker(pose)
 }
}
function core(x,y){
 pixels(ctx,x-12,y-12,['.....aa.....','....abba....','...abbcba...','..abbcccba..','.abbcddccba.','abbcddddccba','abccddddccba','.abccddccba.','..abccccba..','...abccba...','....abba....','.....aa.....'],{a:'#571354',b:'#ff7ad8',c:'#db29b9',d:'#fff'},2);
}

// Use the same launch port for the hacker, the aiming line and each packet.
// In the practice lobby this loop is decorative. No game items are spawned.
function bossFrame(){
 const idle=state.mode==='idle',speed=idle?courseSpeed(state):state.speed;
 const {x,unit,port}=launcher(W,catX,speed);
 const rate=bossRate(speed);
 let lane=state.bossHeight;
 let shot=state.items.find(o=>o.fromBoss&&o.x>0&&!o.used);
 if(idle){
   const period=bossInterval(settings.duration,0);
   const left=period-.16-mod(t,period),h=Math.floor(t/period)%2?59:14;
   shot={kind:'shot',h,x:left*speed*rate,rate};
   lane=reduced.matches?45:aimHeight(t,h,left)
 }
 const shotX=shot?catX+shot.x:Infinity;
 const delay=(shotX-port)/(speed*(shot?.rate??rate));
 const charging=delay>=0&&delay<.24;
 const kick=delay<0&&delay>-.16?Math.sin(-delay*Math.PI/.16):0;
 const line=shot&&shotX>catX+18&&shot.x/(speed*shot.rate)<1.33;
 return {x,unit,port,shot,shotX,charging,kick,line,level:Math.round(F-lane)}
}
let hoodLayer;
function hacker(pose,offline=false,slump=0){
 let g=ctx;
 const hit=state.bossFlash>0&&state.bossFlash<.095;
 const {unit:u,charging,kick}=pose,cast=charging||kick>0;
 const x=pose.x+(reduced.matches?0:Math.round(kick*4+(hit?state.bossFlash*58:0)));
 const y=pose.level-28*u;
 const box=(x,y,w,h,col)=>rect(x,y,w,h,col,g);
 const rapid=state.mode==='playing'&&settings.duration!==60&&state.elapsed-settings.bossAt>=18.2;
 const ink='#0a0c24',glow=hit?'#ffedb4':cast?'#ff5063':rapid?'#ffcf58':'#67ffed';
 const coat={a:ink,b:'#24224a',c:'#443774',d:hit?'#ffa471':'#9460e1',e:'#080d1c',f:'#394774',g:glow,h:'#de6deb'};
 const hood=[
 '..............aaaa','...........aaadddd','.........aadddcccb','........addcccccbb',
 '.......adcccbbbbbb','......adcccbbbbbbb','.....adccbbaaaaaaa','....adccbaaeeeeeee',
 '....adcbbaeeeeeeee','...adcbbaeeeeeeeee','...adcbbaeeeeeeeee','..adcccbaeeeeeeeee',
 '..adcccbaeeeeeeeee','.adccccbaeeeeeeeee','.adcccbbaaeeeeeeee','.adcccbbbaeeeeeeee',
 '.adcccbcbaaaeeeeee','..adccbcccbaaaaaaa','...aabbcccccbbbaaa','....aaabbbcccccccc',
 '...adccaaabbbbbccc','..adccbbbaaabbbbaa','.adccbbbbbbbbbaabb','.adcbbbbcbbbbbbabb',
 'adccbbbcbbbbbbbacb','adcbbbbcbbbbbbbacb','adcbbbcbbbbbbbbbcb','abbbbbaaaaaaaaaaaa'];
 const rows=hood.map(r=>r+[...r].reverse().join(''));
 if(!offline)for(let i=0;i<12;i++){
  const xp=x+(i%2?1:-1)*(u*20+i%4*4),yp=y+mod(i*13-t*21,56);
  box(xp,yp,i%3?2:6,1,i%3?'#ff75c599':'#5cffe6a8')
 }
 if(slump){
   // Rotate a single, fully opaque sprite so no seams open between pixels.
   if(!hoodLayer){
     hoodLayer=document.createElement('canvas');
     hoodLayer.width=76;hoodLayer.height=60
   }
   g=hoodLayer.getContext('2d');
   g.clearRect(0,0,76,60);g.save();g.translate(38-x,-y)
 }
 pixels(g,Math.round(x-u*18),y,rows,coat,u);
 for(let sign of [-1,1]){
  const off=(a,w)=>x+(sign<0?-a-w:a)*u;
  if(offline){
    if(slump<.48)pixels(g,off(2,5),y+10*u,['a...a','.a.a.','..a..','.a.a.','a...a'],{a:'#ff9a9c'},u);
    else pixels(g,off(2,5),y+13*u,['a...a','.aaa.'],{a:'#a6bce4'},u)
  }else{
  box(off(3,5),y+11*u,5*u,2*u,glow);
  box(off(2,4),y+12*u,4*u,2*u,glow);
  box(off(3,2),y+12*u,2*u,u,'#fff');
  }
  box(off(8,1),y+20*u,u,5*u,'#9686cf');
 }
 if(slump){
   g.restore();g=ctx;g.save();
   g.translate(x,y+(20+3*slump)*u);g.rotate(-.17*slump);
   g.drawImage(hoodLayer,-38,-20*u);g.restore()
 }
 // Laptop with glowing skull emblem.
 const pc=['aaaaaaaaaaaaaaaaaaaaaaaaaa','agggggggggggggggggggggggga','abffffffffffffffffffffffba','abfffffffffggggfffffffffba','abffffffffggggggffffffffba','abfffffffggggggggfffffffba','abfffffffggaaggaagffffffba','abfffffffggggggggfffffffba','abfffffffffggggfffffffffba','abfffffffffgfgffffffffffba','abffffffffffffffffffffffba','aaaaaaaaaaaaaaaaaaaaaaaaaa'];
 pixels(g,Math.round(x-13*u),Math.round(y+20*u),pc,offline?{...coat,g:'#1d233f',f:'#1d233f'}:coat,u);
 if(offline){
   box(x-8*u,y+26*u,16*u,u,'#394768');
   box(x+9*u,y+29*u,u,u,'#f78179')
 }
 box(x-16*u,y+32*u,32*u,2*u,ink);box(x-15*u,y+32*u,30*u,u,'#9284c1');
 box(x-12*u,y+34*u,24*u,u,offline?ink:glow);
 if(cast&&!offline){
   const size=charging?3+Math.round(mod(t*10,1)*2):5;
   const px=x-Math.round(13*u),py=pose.level;
   box(px-size-1,py-size-1,size*2+2,size*2+2,'#982143');
   box(px-size,py-size,2*size,2*size,'#ff485a');
   box(px-2,py-2,4,4,'#fffcd7');
   if(charging)for(let i=-1;i<=1;i++)box(px-11,py+i*7,4,1,'#ffaaa5')
 }
}
// The whole character settles onto the floor. The hood droops over the
// unlit laptop while the network comes back online.
function shutdown(pose){
 const elapsed=FINALE_SECONDS-state.finale-.38;
 if(elapsed<0){hacker(pose);return}
 const restore=Math.min(1,Math.max(0,(elapsed-.48)/.75));
 if(restore>0){
   ctx.save();ctx.globalAlpha=restore*.87;
   gradient('#09224b','#07698a','#6ee6cd');
   for(let j=0;j<30;j++)rect(mod(113*j,W),mod(31*j,F),1,1,'#96fff2');
   ctx.restore()
 }
 const p=reduced.matches?1:Math.min(1,elapsed/.64);
 const fall=p*p*(3-2*p);
 const rest=F-7*pose.unit-1;
 const level=Math.round(pose.level+(rest-pose.level)*fall);
 const slump=reduced.matches?1:Math.min(1,Math.max(0,(elapsed-.27)/.53));
 const recoil=reduced.matches?0:Math.round(4*Math.sin(Math.PI*Math.min(1,elapsed/.27)));
 rect(pose.x-15*pose.unit,F-1,30*pose.unit,1,'#153b64');
 hacker({...pose,level,x:pose.x+recoil},true,slump)
}
function victoryOverlay(pose){
 const age=FINALE_SECONDS-state.finale,elapsed=age-.38;
 const x=pose.x,y=pose.level-2*pose.unit;
 if(reduced.matches&&age<1.4)return;
 ctx.save();
 if(elapsed<0){
   // Send the collected core back along a short arc.
   const at=v=>[catX+12+(x-catX-12)*v,F-state.launchHeight-17+(y-F+state.launchHeight+17)*v-19*Math.sin(v*Math.PI)];
   const progress=age/.38;
   for(let i=10;i>0;i--){
     const [tx,ty]=at(Math.max(0,progress-i*.023));
     rect(tx,ty-2,5,4,i%2?'#fd79d9':'#fff8fc')
   }
   core(...at(progress))
 }
 if(age>=1.4){
   const p=(age-1.4)/1.2;
   const colors=['#ffdd65','#8bffce','#affaff','#ff95d0'];
   if(!reduced.matches)for(let i=0;i<44;i++){
     const cx=mod(i*113+Math.sin(i+p*5)*12,W),cy=mod(i*39,F*.65)+p*F*.84-20;
     if(cy>F-4||cy<37||Math.abs(cx-pose.x)<20*pose.unit&&cy>F-37*pose.unit)continue;
     rect(cx,cy,2+(i%3),i%2?2:4,colors[i%4])
   }
   ctx.globalAlpha=Math.min(1,p*8);
   const mid=Math.round(W/2),base=Math.round(Math.min(F*.59,F-36*pose.unit-17));
   // A green status light and a seven-row pixel wordmark.
   const font={L:[16,16,16,16,16,16,31],I:[31,4,4,4,4,4,31],N:[17,25,25,21,19,19,17],
     K:[17,18,20,24,20,18,17],U:[17,17,17,17,17,17,14],P:[30,17,17,30,16,16,16]};
   rect(mid-63,base-15,126,31,'#072340');rect(mid-61,base+14,122,2,'#05b292');
   pixels(ctx,mid-54,base-7,['......a','.....aa','....aa.','a..aa..','.aaa...','..a....'],{a:'#69ffb5'},2);
   [...'LINK UP'].forEach((ch,i)=>font[ch]?.forEach((row,j)=>{
     for(let k=0;k<5;k++)if(row&(16>>k))rect(mid-32+i*12+k*2,base-7+j*2,2,2,'#e2fffa')
   }))
 }
 ctx.restore()
}
function barricade(x){
 const ink='#372139';
 for(const dx of [-10,10]){
  rect(x+dx-2,F-25,5,25,ink);rect(x+dx-1,F-24,2,21,'#ec6423');
  rect(x+dx-5,F-3,11,3,ink);
  rect(x+dx-3,F-30,7,7,ink);rect(x+dx-2,F-29,5,5,Math.sin(6*t)>0?'#ffe398':'#ff7c36')
 }
 for(const dy of [24,13]){
  rect(x-16,F-dy,33,10,ink);
  rect(x-15,F-dy+1,31,8,'#ffbf38');
  for(let i=0;i<7;i++)for(let j=0;j<31;j++)if((j+i)%11<5)rect(x-15+j,F-dy+2+i,1,1,'#322740')
 }
}
// The panel is already removed. The cones are markers, not obstacles.
function safetyCone(x){
 const ink='#401d27';
 pixels(ctx,x-7,F-16,[
  '......aaa......',
  '.....abcba.....',
  '.....abcba.....',
  '....abbccda....',
  '....aeeeefa....',
  '....aeeeefa....',
  '...abbccccda...',
  '...abbccccda...',
  '...abccccdda...',
  '..aeeeeeefffa..',
  '..aeeeeeefffa..',
  '.abbccccccddda.',
  '.abcccccccddda.',
  'aaaaaaaaaaaaaaa',
  'aggggggggggggga',
  'aaaaaaaaaaaaaaa'
 ],{a:ink,b:'#ffa14a',c:'#ff5919',d:'#d7360e',e:'#fffefa',f:'#ffc9ab',g:'#62464f'});
}
function floorOpening(x){
 // A dark service void, cut edges of two tiles and exposed cable runs.
 rect(x-24,F,48,19,'#050d20');
 for(let i=-23;i<24;i++){
  const depth=Math.round(5*Math.cos(i*.062));
  rect(x+i,F+4+depth,1,2,'#254886');
  rect(x+i,F+6+depth,1,1,'#32abcd');
  rect(x+i,F+9+depth,1,2,'#852c2e');
  rect(x+i,F+9+depth,1,1,'#e96937');
  rect(x+i,F+14+Math.round(2*Math.sin(i*.12)),1,1,'#394860');
 }
 for(const side of [-1,1]){
  const edge=x+side*24;
  rect(edge-1,F,3,19,'#122439');
  rect(edge-1,F,3,6,'#97a8b6');
  rect(edge-1,F,3,2,'#e6eff8');
  rect(edge+side*2-1,F+6,3,13,'#536a7d');
  rect(edge+side*2-1,F+8,3,2,'#8399a9');
  safetyCone(x+side*34);
 }
}
function attack(g,x,y,u=1){
 pixels(g,x,y,['..aaaaaaaaaaaa..','.abbbbbbbbbbbba.','abccccccccccccba','abccddccccddccba','abcccddccddcccba','abccccddddccccba','abccccddddccccba','abcccddccddcccba','abccddccccddccba','abccccccccccccba','.abbbbbbbbbbbba.','..aaaaaaaaaaaa..'],{a:'#510b31',b:'#ff7980',c:'#e81944',d:'#fff5d1'},u)
}
function packetTrain(x,y){
 for(let i=0;i<3;i++)rect(x+13+mod(t*65+i*7,13),y+i*6-7,12-i*3,2,i===1?'#ff375a':'#ff8b8c');
 attack(ctx,x+7,y-6);attack(ctx,x-13,y-9,1.5)
}
function laneGuide(o,port=W-2){
 const y=F-o.h;
 const end=Math.min(port,catX+o.x-16);
 if(end<=catX+18)return;
 for(let x=catX+20;x<end;x+=9){
  rect(x,y-1,5,3,'#520c385c');rect(x,y,5,1,'#ffdbbf')
 }
 if(!o.fromBoss&&o.x+catX>W-8){
  for(let j=0;j<6;j++){rect(W-13+j,y-j,5,2,'#ff374f');rect(W-13+j,y+j,5,2,'#ff374f')}
 }
}

// A chain and flukes give the overhead obstacle a single clear silhouette.
function mooring(cx){
 const bottom=F-45;
   const palette={a:'#10253b',b:'#618499',c:'#cae4e9',d:'#365066',e:'#fa8e52'};
   for(let y=bottom-65;y>0;y-=12){
     if(y<43&&(cx<130||cx>W-116))continue;
     pixels(ctx,cx-4,y,['.aa.','acba','abda','abda','adda','.aa.'],palette,2);
     rect(cx-1,y-2,2,6,palette.c)
   }
   // A dangling anchor with a wide fluke and a safe gap below its tip.
   const half=['..........aaa','.........acbb','.........abd.','.........add.','..........abb','...........ab',
      '......aaaaaaa','.....accccccc','.....abbbbbbb','......aaaaaab','...........ab','...........ab',
      '...........ab','...a.......ab','..aca......ab','.acbba.....ab','acbbbba....ab','aaabaaaa...ab',
      '..acba.....ab','...acba....ab','...adcbba..ab','....adccbaabb','.....addccbbb','.......addbbb','.........addb','...........aa'];
   pixels(ctx,cx-25,bottom-52,half.map(row=>row+[...row.slice(0,-1)].reverse().join('')),palette,2);
   for(const sign of [-1,1])rect(cx+sign*10-2,bottom-38,4,4,palette.e);
}
function inspector(x){
 // Low tracked inspection ROV with a forward camera and lamp.
 const ink='#11263c',edge='#78b6c7',orange='#ff9d29';
 ctx.save();
 for(let i=0;i<19;i++)rect(x-21-i,F-17-Math.floor(i*.21),1,4+Math.floor(i*.42),'#cafffc53');
 rect(x-20,F-11,40,11,ink);rect(x-22,F-9,44,7,ink);
 for(let i=0;i<5;i++){
   const cx=x-16+i*8;
   rect(cx-3,F-8,6,5,edge);rect(cx-2,F-7,4,3,'#364e71')
 }
 for(let i=0;i<9;i++)rect(x-20+i*4+mod(dist,4),F-2,2,1,edge);
 rect(x-18,F-24,36,14,ink);rect(x-16,F-22,32,10,orange);
 rect(x-14,F-24,26,3,'#ffe388');rect(x-10,F-28,17,5,ink);
 rect(x-8,F-26,14,2,edge);
 rect(x-21,F-22,12,11,ink);rect(x-19,F-20,8,7,'#65ebf4');
 rect(x-17,F-19,5,5,'#115085');rect(x-17,F-19,2,2,'#fff');
 rect(x-23,F-17,3,4,'#fff8bc');
 for(let i=0;i<3;i++)rect(x+i*4,F-19,2,5,'#895020');
 rect(x-2,F-34,9,7,ink);rect(x,F-32,5,4,'#ffe58b');
 rect(x+1,F-32,2,2,'#fff');
 rect(x+15,F-21,6,8,ink);rect(x+17,F-19,2,4,edge);
 for(let i=0;i<3;i++){
  const a=mod(t*15+i*9,27);
  rect(x+20+Math.sin(a*.4)*2,F-24-a,2,2,'#acfaff9c')
 }
 ctx.restore()
}
function cloudServer(x,h,w,earned,bonus=false){
 const y=F-h,left=Math.round(x-w/2);
 rect(left,y,w,15,'#122645');rect(left+2,y+2,w-4,11,'#375284');
 rect(left+1,y,w-2,2,earned?'#8effb0':bonus?'#ffeb87':'#a3ffff');
 if(bonus&&!earned)for(const dir of [-1,1]){
   const dx=x+dir*19;
   rect(dx-2,y-23,5,1,'#fff0b7');rect(dx,y-25,1,5,'#fff0b7')
 }
 rect(left+6,y+15,w-12,2,'#2495cd');
 for(let i=6;i<w-30;i+=4)rect(left+i,y+5,2,6,'#172b50');
 for(let j=0;j<3;j++)rect(left+w-22+j*6,y+6,3,3,earned?'#82ffbe':'#8aecff');
 if(!earned){
   const cy=y-22+Math.round(Math.sin(t*4+x*.02));
   mail(ctx,x-10,cy-7,1.5);
   pixels(ctx,x-7,cy-8,['...a...','..aba..','aaabaaa','abbbbba','.abbba.','.ababa.','ab...ba'],{a:'#783353',b:'#ffffb6'},2);
   rect(x+9,cy-12,1,5,'#fffacd');rect(x+7,cy-10,5,1,'#fffacd')
 }
}
function doubleMark(x,y){
 pixels(ctx,x-9,y-12,['....a....','...aba...','..abbba..','.abbabba.','abba.abba','aaa.a.aaa','...aba...','..abbba..','.abbabba.','abba.abba','aaa...aaa'],{a:'#392140',b:'#fff4a3'},2)
}

function scene(pose){
 if(state.stage===1)racks();
 else if(state.stage===2)sea();
 else if(state.stage>=3)skyWorld(state.stage===4,pose);
 else{
 let sky=ctx.createLinearGradient(0,0,0,F);sky.addColorStop(0,night?'#142954':'#87d6f9');sky.addColorStop(.74,night?'#544b92':'#d8f5ff');sky.addColorStop(1,night?'#bb7798':'#fff4d5');ctx.fillStyle=sky;ctx.fillRect(0,0,W,H);
 for(let i=0;i<40;i++){
 const x=mod(i*137-dist*.025,W),y=4+(i*43)%(F-15);
 if(night||i%6===0){rect(x,y,1,1,'#ffffff');if(i%6===0){rect(x-1,y,3,1,'#ffffffb0');rect(x,y-1,1,3,'#ffffffb0')}}
 }
 const sx=Math.floor(W*.76),sy=Math.floor(F*.42);
 for(let j=-17;j<=17;j++){let b=Math.round(Math.sqrt(300-j*j));rect(sx-b,sy+j,2*b,1,night?'#fffbd2':'#fff5b5')}
 if(night)for(let j=-15;j<=15;j++){let b=Math.round(Math.sqrt(236-j*j));rect(sx-b-6,sy+j-4,2*b,1,'#334077')}
 for(let j=0;j<Math.ceil(W/112)+1;j++){
 const x=mod(j*112+28-dist*.058,(Math.ceil(W/112)+1)*112)-63,y=Math.floor(F*.23)+[10,0,21,12,4][j%5];
 cloud(x,y,night?'#8895d242':'#ffffffda');rect(x+25,y+20,27,2,night?'#ffffff18':'#ffffffa0')
 }
 for(let layer=0;layer<2;layer++){
 const c=night?['#505289','#333e73']:['#a3d9ed','#77bbd6'],side=night?['#474c83','#29365f']:['#97d0e7','#68aeca'];
 const stride=layer?26:17,offset=Math.floor(dist*(layer?.15:.08)),start=Math.floor(offset/stride);
 for(let i=start-1;i<start+W/stride+2;i++){
 const x=i*stride-offset,hash=Math.abs(Math.floor(Math.sin(i*27+5)*18491)),h=layer?12+hash%29:21+hash%38,w=stride-1-hash%5,y=F-h;
 rect(x,y,w,h,c[layer]);rect(x+w-4,y,4,h,side[layer]);rect(x+2,y-3,w-6,3,side[layer]);
 if(hash%3===0){rect(x+5,y-10,1,8,side[layer]);rect(x+5,y-10,1,1,night?'#ffbc8e':'#fff')}
 for(let yy=y+3;yy<F-3;yy+=5)for(let xx=x+2;xx<x+w-5;xx+=4)if((yy+xx+hash)%5)rect(xx,yy,2,2,night?((yy+xx)%3?'#566699':'#ffd989'):'#c5eaf6');
 }
 }
 // A lattice communications tower and suspended data lines
 const tx=Math.round(mod(W*.665-dist*.11,W+150)-30),ty=F-83;
 const steel=night?'#8a93d5':'#569cba',lit=night?'#ff9a7b':'#f57952';
 rect(tx,ty,1,23,steel);rect(tx-1,ty+6,3,14,steel);
 for(let j=0;j<5;j++)rect(tx-1,ty+4+j*3,3,1,'#effaff');
 for(let j=0;j<62;j++){
 const dx=Math.floor(2+Math.pow(j/65,2)*15);
 rect(tx-dx,ty+21+j,2,1,steel);rect(tx+dx-1,ty+21+j,2,1,steel);
 if(j%9===0)rect(tx-dx,ty+21+j,dx*2,1,steel);
 const bw=Math.round((j%9)/9*2*dx);rect(tx-dx+bw,ty+21+j,1,1,steel);rect(tx+dx-bw,ty+21+j,1,1,steel)
 }
 for(let j of [20,42]){rect(tx-j/4-1,ty+j,j/2+3,5,steel);rect(tx-j/4,ty+j+1,j/2+1,2,'#d2eff7')}
 rect(tx-1,ty-1,3,3,lit);
 const pole=night?'#212f53':'#4986a1',spacing=104,offset=Math.floor(dist*.29);
 for(let x=mod(37-offset,spacing)-spacing;x<W+10;x+=spacing){
 for(let j=0;j<spacing;j++){let bend=Math.round(Math.sin(Math.PI*j/spacing)*11);rect(x+j,F-36+bend,1,1,pole);rect(x+j,F-33+Math.round(bend*.7),1,1,pole)}
 rect(x-1,F-41,3,41,pole);rect(x-6,F-36,13,2,pole);rect(x-5,F-38,2,2,pole);rect(x+4,F-38,2,2,pole)
 }
 for(let x=-mod(Math.floor(dist*.48),24);x<W;x+=24){
 rect(x,F-6,24,6,pole);rect(x+3,F-8,13,2,pole);rect(x+5,F-10,7,2,pole);
 }
 }
 rect(0,F,W,19,'#16334b');rect(0,F+1,W,3,'#dcf4f8');rect(0,F+4,W,2,'#6e9cad');rect(0,F+8,W,11,'#29526a');
 for(let x=-mod(Math.floor(dist),48);x<W;x+=48){
 rect(x,F+1,2,5,'#28506a');rect(x+3,F+8,1,11,'#16334b');rect(x+6,F+10,3,2,'#142d46');
 for(let k=0;k<5;k++)rect(x+14+k*4,F+10,2,6,'#183851');
 rect(x+37,F+11,5,2,'#53d9e8');rect(x+43,F+11,2,2,'#a4eef3')
 }
}
// The pickup icons use a 14 x 11 grid. The worn pieces use smaller,
// pose-specific drawings so the eye line and the paws stay readable.
const gearArt={
 helmet:['..............','.....aaaa.....','...aabbbcaa...','..abbbbdccca..','.abbbbdedccca.','.abbbdeeedcca.','.abbbbdedccca.','.acccccccccca.','abbbbbbbbbbbba','.aaaaaaaaaaaa.','..............'],
 jacket:['...aaa..aaa...','..adbbaabbda..','.acdfcddcfdca.','acccbfccfbccca','adddddddddddda','affaffccffaffa','accaffccffacca','.aaaffccffaaa.','...acccccca...','...adddddda...','....aaaaaa....'],
 shoes:['..............','..aaaaa.......','.abbbbba......','.acbbbcaa.....','.abbbefbbaa...','.abbbbefbbbaa.','.abbbbbbbbbcba','.accccccccccca','.affffffffffa.','..aaaaaaaaaa..','..............']
};
const colors={
 helmet:{a:'#182e50',b:'#fff',c:'#d3e4f6',d:'#fff',e:'#048774'},
 jacket:{a:'#102b50',b:'#d9f4ff',c:'#2667c6',d:'#16478a',f:'#469bff'},
 shoes:{a:'#08192a',b:'#141b29',c:'#43536a',e:'#b5def0',f:'#97eced'}
};
const gearLabel={helmet:'ヘルメット',jacket:'作業着',shoes:'静電靴'};
function gearIcon(g,part,x,y,scale){
 pixels(g,x,y,gearArt[part],colors[part],scale)
}
function hardHat(x,y,ears=true){
 // Leave an ear on either side of the shell.
 const ear={a:'#191c29',b:'#fff2e8'};
 if(ears)pixels(ctx,x,y,['a...','aa..','aba.','abba','aaaa'],ear);
 if(ears)pixels(ctx,x+11,y,['...a','..aa','.aba','abba','aaaa'],ear);
 pixels(ctx,x,y,['.....aaaaaa.....','...aabbbbbbaa...','..abbbbbebbcca..','.abbbbbeeebcca..','.abbbbbbebbcca..','.abbbbbbbbbcca..','.accccccccccca..','abbbbbbbbbbbbbba','.aaaaaaaaaaaaaa.'],
 colors.helmet)
}
function uniform(x,y){
 pixels(ctx,x,y,['..aaaaaaaaaa...','.affffffffcda..','afcccccccbbca..','abbbbbbbbbbcda.','acccccccccccca.','adcbbbcddccccca','adcfcccdccfccca','adcccccdcccccda','.addddddccddaa.','..aaaaaaddaa...','........aa.....'],colors.jacket)
}
// x and the height of the sole relative to each running frame's baseline.
const paws=[
 [[-3,-2],[6,-2],[2,0]], [[-17,-1],[-12,-3],[12,-2],[7,0]],
 [[-20,-1],[-15,0],[18,-1],[13,0]], [[-12,-2],[0,-2],[4,0]],
 [[-6,-4],[4,-3],[0,0]], [[-5,-2],[6,-3],[0,0]],
 [[-15,0],[10,-4],[4,-1]], [[-18,-1],[-12,-1],[14,-2],[10,0]]
];
function footwear(contacts){
 for(const [x,y] of contacts){
  pixels(ctx,x-2,y-4,['.aaa..','acbba.','abbbba','.afffa'],colors.shoes)
 }
}
const tryOn=new Set();
let lastKit='';
function showKit(){
 const fitting=state.mode==='idle'&&!!options.onStage;
 const parts=fitting?[...tryOn]:state.gear;
 const signature=Number(fitting)+parts.join();
 if(signature===lastKit)return;
 lastKit=signature;
 setText($('kitLabel'),fitting?'試着':'装備');
 for(const part of gearTypes){
   const btn=$(part),worn=parts.includes(part);
   btn.disabled=!fitting;
   btn.setAttribute('aria-pressed',String(worn));
   btn.title=gearLabel[part]+(fitting?'を試着（開始時にリセット）':worn?'を装備中':'は未装備');
   btn.setAttribute('aria-label',btn.title)
 }
}
for(const part of gearTypes){
 const btn=$(part);
 gearIcon(btn.querySelector('canvas').getContext('2d'),part,0,0,2);
 btn.onclick=e=>{
   if(paused||destroyed||!options.onStage||state.mode!=='idle')return;
   if(tryOn.has(part))tryOn.delete(part);else tryOn.add(part);
   if(e.detail)world.focus({preventScroll:true});
   hud();schedule()
 }
}
function resize(){
 const b=world.getBoundingClientRect();
 if(!b.width||!b.height)return;
 const view=camera(b.width,b.height,waiting);
 if(W===view.w&&H===view.h&&catX===view.playerX)return;
 W=game.width=view.w; H=game.height=view.h;
 F=H-(waiting?12:19);catX=view.playerX;
 ctx.imageSmoothingEnabled=false;
 if(paused)draw();else schedule();
}
// Recoil is a drawing offset only. Physics, jump timing and the camera stay stable.
function drawRunner(idle,mode,sample){
 const {burst,fall,impact,reaction}=state;
 const height=sample?.height??state.height;
 const worn=part=>idle?tryOn.has(part):state.gear.includes(part);
 const falling=fall>0;
 const hurt=reaction==='hit' && impact>0, protectedHit=impact>0&&!hurt;
 const progress=1-impact/.36;
 const moving=!reduced.matches;
 const recoil=hurt&&!falling&&moving?Math.sin(Math.PI*Math.pow(progress,.73)):0;
 const elapsedFall=.56-fall;
 const drop=elapsedFall<.185?56*(elapsedFall/.185)**2:elapsedFall<.31?56:-18*Math.sin(Math.PI*(elapsedFall-.31)/.25);
 const winTime=mode==='won'?FINALE_SECONDS-state.finale:0;
 const hop=moving&&winTime>1.38&&winTime<2.28?Math.abs(Math.sin((winTime-1.38)*Math.PI/.45))*14:0;
 const footY=Math.round(F-height-hop+(falling?drop:0));
 const pose=sample?.pose??(sample?.air?(sample.second?5:2):hurt?0:state.jumps===2?5:state.jumps===1?2:Math.floor(strideClock)%8);
 const f=frames[pet&&hurt?8:pose];
 if(!waiting&&!falling)rect(catX-16,F-(state.support?.h??0),32,1,'#12345287');
 if(!waiting&&!falling&&!hurt&&(height<1||state.support)&&(idle||mode==='playing')){
   const rush=moving&&!idle?lateBoost(state)/.24:0;
   for(let k=0;k<3;k++){
     const length=3+k+Math.round((3+k*2)*rush);
     rect(catX-24-k*4-length-Math.floor(dist*.3)%5,footY-3-k*3,length,1,'#fff')
   }
 }
 if(burst>0){
  ctx.fillStyle='#fff89c66';ctx.strokeStyle='#ffd431';ctx.lineWidth=2;
  ctx.beginPath();ctx.arc(catX,footY-14,25+Math.sin(t*6),0,2*Math.PI);ctx.fill();ctx.stroke()
 }
 if(burst>0)for(let i=0;i<11;i++)rect(catX-16-(t*95+i*7)%52,footY-2-i*2,6,2,i%2?'#ffce27':'#fffbad');
 ctx.save();
 if(falling && elapsedFall<.31){
  // Mask the sprite behind the edges as it drops into the service void.
  const hole=state.items.find(o=>o.kind==='pit'&&o.passed&&o.x<=21);
  const center=catX+(hole?.x??0);
  ctx.beginPath();ctx.rect(0,0,W,F);ctx.rect(center-23,F,46,19);ctx.clip();
 }
 const x=catX-Math.round(recoil*7),y=footY-Math.round(recoil*9);
 ctx.translate(x,y-15);
 ctx.rotate(-.32*recoil+(falling&&moving&&elapsedFall<.25?elapsedFall*1.6:0));
 ctx.translate(0,15);
 if(pet){
   ctx.drawImage(f.c,-28,-44);
   if(worn('jacket'))uniform(-9,f.body-5);
   if(worn('shoes'))footwear(f.feet);
   if(worn('helmet'))hardHat(4,f.head-12,false);
 }else if(f){
   const sy=-Math.round((f.bottom+1)*56/439);
   ctx.drawImage(f.c,0,0,438,439,-28,sy,56,56);
   if(hurt){
    // Closed eyes and open mouth on the braced pose.
    const faceY=sy+24;
    rect(11,faceY-1,8,5,'#fff');
    for(let j=0;j<3;j++){
     const d=j===1?1:0;
     rect(11+d,faceY+j,2,1,'#181725');
     rect(17-d,faceY+j,2,1,'#181725')
    }
    rect(13,faceY+4,4,2,'#291e30');rect(14,faceY+5,2,1,'#fa6d77')
   }
   if(worn('jacket'))uniform(-9,sy+25);
   if(worn('shoes'))footwear(paws[pose]);
   if(worn('helmet'))hardHat(4,sy+12);
 }
 ctx.restore();
 if(impact>0&&reaction==='block'){
  const u=moving?progress:0;
  ctx.save();ctx.globalAlpha=Math.min(1,impact*7);
  for(let i=0;i<9;i++){
    const angle=i*Math.PI*2/9,r=16+u*24;
    rect(catX+Math.cos(angle)*r,footY-17+Math.sin(angle)*r,3,3,i%2?'#f6ffff':'#5fe4ff')
  }
  for(const part of state.lostGear){
    const j=gearTypes.indexOf(part);
    ctx.save();
    ctx.translate(catX+11-j*10+(j-1)*32*u,footY-27+10*j-Math.sin(u*Math.PI)*16-u*10);
    ctx.rotate((j-1.35)*u*2);gearIcon(ctx,part,-7,-5,1);ctx.restore()
  }
  ctx.restore()
 }
 if(hurt){
  const starsY=Math.max(14,F-height-45);
  ctx.save();ctx.globalAlpha=Math.min(1,impact*10);
  const arc=progress*(moving?3.8:0);
  for(let i=0;i<3;i++){
   const a=arc+i*Math.PI*2/3;
   const sx=x+6+Math.round(Math.cos(a)*16),sy=starsY+Math.round(Math.sin(a)*5);
   pixels(ctx,sx-3,sy-3,['...a...','..aba..','aabccaa','.abcca.','..aba..','.ab.ba.','.a...a.'],{a:'#954b0f',b:'#ffbe22',c:'#fff894'})
  }
  if(progress<.52&&!falling)for(let j=-2;j<=2;j++){
   const a=j*.68,rad=progress*(moving?24:0);
   rect(catX+18+Math.cos(a)*rad,F-height-15+Math.sin(a)*rad,3,3,'#ff8847')
  }
  ctx.restore()
 }
 if(protectedHit&&reaction==='safe'){
  ctx.save();ctx.globalAlpha=Math.min(1,impact*5);
  ctx.beginPath();ctx.arc(catX,F-height-14,22+(moving?progress*18:0),0,Math.PI*2);
  ctx.strokeStyle='#61efff';ctx.lineWidth=2;ctx.stroke();ctx.restore()
 }
}
function draw(){
 if(!W||!H)return;

 const pose=state.stage===4?bossFrame():null;
 scene(pose);
 if(ideaAge!==null){
   const sample=options.courseIdea({stage:state.stage,age:ideaAge,W,F,catX,ctx,mail,mooring,inspector,cloudServer,reduced:reduced.matches});
   drawRunner(true,'idle',sample);return
 }
 if(!reduced.matches&&state.mode==='playing'&&lateBoost(state)>0){
   // Short light trails stay above the jump path or behind the runner.
   const rush=lateBoost(state)/.24;
   ctx.save();ctx.globalAlpha=rush*.46;
   for(let i=0;i<10;i++){
     const x=mod(i*197-dist*(.88+.14*(i%3)),W+60)-35;
     const y=i%2?F-15-mod(i*11,24):F-117-mod(i*23,18);
     if(y<47&&(x<132||x>W-120)||x>catX-54&&x<catX+27||pose&&x>pose.port-38)continue;
     const length=Math.round((8+(i*7)%19)*rush);
     rect(x,y,length,1,'#c5f7ff')
   }
   ctx.restore()
 }
 const {items,mode}=state;
 const idle=mode==='idle';
 /** @type {import('./engine.js').Item[]} */
 const demo=[{x:W*.48,h:24,kind:'wall'},{x:W*.48-30,h:55,kind:'mail'},{x:W*.48,h:70,kind:'mail'},{x:W*.48+30,h:55,kind:'mail'},{x:W*.68,h:98,kind:'shield',gear:[...tryOn].at(-1)||'helmet'},{x:W*.86,h:22,kind:'mail'}];
 if(state.stage===0)demo[0].kind='works';
 if(state.stage===1){demo[0].kind='pit';demo[5].kind='works'}
 if(idle&&state.stage===2){
   demo.length=0;demo.push({kind:'anchor',x:W*.4,h:45},{kind:'rov',x:W*.8,h:33});
   for(let i=-1;i<=1;i++)demo.push({kind:'mail',x:W*.4+i*24,h:14},{kind:'mail',x:W*.8+i*23,h:70-Math.abs(i)*15})
 }
 if(idle&&state.stage===3){
   demo.length=0;
   for(const [i,h] of [52,76,54].entries())demo.push({kind:'server',h,x:W*(.32+i*.27),span:Math.round(W*.215)});
   for(let x=W*.28;x<W;x+=30)demo.push({kind:'mail',x,h:14})
 }
 if(pose&&idle){
   const floor=pose.shot.h>40;
   demo.length=0;
   demo.push({kind:'core',x:W*.47,h:floor?15:70});
   if(W>245)for(const dir of [-1,1])demo.push({kind:'mail',x:W*.47+dir*32,h:floor?15:56});
   if(!reduced.matches&&pose.shotX>catX+36)demo.push({kind:'shot',fromBoss:true,h:pose.shot.h,x:pose.shotX})
 }
 const incoming=warning(state);
 if(incoming&&needsDouble(incoming)&&incoming.x+catX>W+12)doubleMark(W-13,F-53);
 if(pose?.line)laneGuide({...pose.shot,fromBoss:true},pose.port);
 else if(incoming?.kind==='shot'&&!incoming.fromBoss)laneGuide(incoming);
 if(W>330&&state.stage===0)demo.push({kind:'mail',x:W*.29,h:22},{kind:'mail',x:W*.86-31,h:22},{kind:'mail',x:W*.86+31,h:22});
 // Bubbles connect the moving pickups but never carry a collision box.
 if(!idle&&state.stage===2){
   let last;
   for(const o of items){
     if(o.used||o.wavePhase===undefined)continue;
     if(last&&last.x<W-catX&&o.x>-catX&&o.x-last.x<65){
       for(const f of [.36,.5,.64]){
         const x=catX+last.x+(o.x-last.x)*f,y=F-last.h+(last.h-o.h)*f;
         rect(x-1,y-1,2,2,f===.5?'#eeffff':'#66cfd7')
       }
     }
     last=o
   }
 }
 for(const o of idle?demo:items){
  if(o.used||o.choice?.taken)continue;
  const x=Math.round(o.x+(idle?0:catX));
  if(o.kind==='server'){if(x>=-o.span/2&&x<=W+o.span/2)cloudServer(x,o.h,o.span,o.earned,o.bonus===3);continue}
  if(x>W+44||x< -45)continue;
  if(o.kind==='rov'){inspector(x);continue}
  if(o.kind==='anchor'){mooring(x);continue}
  if(o.fromBoss&&(!pose||x>pose.port))continue;
  if(pose&&!idle&&!isThreat(o)&&x>pose.port-14)continue;
  if(o.kind==='shot'){
   if(o.fromBoss){
     ctx.save();
     // Uncover the train from the laptop, never from behind the hood.
     ctx.beginPath();ctx.rect(0,0,pose.port+2,F);ctx.clip();
     packetTrain(x,F-o.h);ctx.restore()
   }else packetTrain(x,F-o.h);
   continue
  }
  if(o.kind==='pit'){floorOpening(x);continue}
  if(o.kind==='works'){barricade(x);continue}
  if(o.kind==='wall'){
   const span=o.span||1;
   for(let j=0;j<span;j++){
    const bx=x-span*12+j*24;
    if(needsDouble(o))brick(ctx,bx,F-48,2);
    if(o.h>24)brick(ctx,bx,F-o.h,2);
    brick(ctx,bx,F-24,2);
    if(needsDouble(o))doubleMark(x,F-38);
   }
   continue
  }
  const y=Math.round(F-o.h+(o.wavePhase!==undefined?0:Math.sin(t*4+x/30)*1.6));
  if(o.kind==='core'){core(x,y);continue}
  if(o.kind==='shield'){
    ctx.save();
    ctx.fillStyle='#d2faffdd';ctx.strokeStyle='#3c90ac';ctx.lineWidth=1;
    ctx.beginPath();ctx.arc(x,y,16+Math.sin(t*5),0,2*Math.PI);ctx.fill();ctx.stroke();
    gearIcon(ctx,o.gear??'helmet',x-14,y-11,2);ctx.restore()
  } else {
    mail(ctx,x-10,y-7,1.5,o.upper);
    if(o.upper&&o.h===70){
      pixels(ctx,x-6,y-20,['..aa..','.abba.','abaaba','aa..aa'],{a:'#003358',b:'#81ffff'},2)
    }
  }
  if(Math.sin(t*5+x)>.1){rect(x+11,y-10,1,5,'white');rect(x+9,y-8,5,1,'white')}
 }
 drawRunner(idle,mode);
 if(state.finale>0){
   victoryOverlay(pose);
   if(!previewing&&state.finale<1.15&&clearStatus(state).perfect){
     const bounce=reduced.matches?0:Math.sin((1.15-state.finale)*5)*3;
     goldCrown(ctx,catX+4,Math.round(F-state.height-51-bounce))
   }
 }
 if(state.bossFlash>0&&pose){
   const u=1-state.bossFlash/.32;
   for(let i=0;i<6;i++){
    const v=Math.max(0,u-i*.024);
    const origin=F-state.launchHeight-14;
    rect(catX+(pose.x-catX)*v,origin+(pose.level-2*pose.unit-origin)*v-16*Math.sin(Math.PI*v),6,3,i?'#f592ef':'#fff')
   }
 }
 for(const p of state.pulses){
   const x=Math.round(catX+p.x),y=Math.round(F-p.h);
   ctx.globalAlpha=Math.min(1,p.life*5);
   for(let i=0;i<7;i++){
     const a=i*2*Math.PI/7,r=(.56-p.life)*38;
     rect(x+Math.cos(a)*r,y+Math.sin(a)*r,2,2,p.color)
   }
   ctx.font='bold 10px monospace';ctx.textAlign='center';ctx.fillStyle='#112e4e';
   ctx.lineWidth=2;ctx.strokeStyle='#112e4e';ctx.strokeText(p.label,x,y);
   ctx.fillStyle=p.color;ctx.fillText(p.label,x,y);ctx.globalAlpha=1;
 }
}
attack($('hostile').getContext('2d'),0,0,1.5);
const arcade=$('arcade'),board=options.scoreTable;
let standing=null;
best=Math.max(best,board.read()[0]?.score??0);
const resultTime=seconds=>Math.floor(seconds/60)+':'+String(Math.floor(seconds%60)).padStart(2,'0');
function marquee(id,word,tint,shade){
 const canvas=$(id);
 const glyphs={
 F:[31,16,16,30,16,16,16],
 D:[30,17,17,17,17,17,30],N:[17,25,21,21,19,17,17],W:[17,17,17,21,21,21,10],'!':[4,4,4,4,4,0,4],
 A:[14,17,17,31,17,17,17],C:[15,16,16,16,16,16,15],E:[31,16,16,30,16,16,31],
 G:[15,16,16,23,17,17,15],H:[17,17,17,31,17,17,17],I:[31,4,4,4,4,4,31],
 L:[16,16,16,16,16,16,31],M:[17,27,21,21,17,17,17],O:[14,17,17,17,17,17,14],
 P:[30,17,17,30,16,16,16],R:[30,17,17,30,20,18,17],S:[15,16,16,14,1,1,30],
 T:[31,4,4,4,4,4,4],V:[17,17,17,17,17,10,4],5:[31,16,16,30,1,1,30]
 };
 canvas.width=word.length*6-1;
 const g=canvas.getContext('2d');
 for(const y of [1,0])for(let i=0;i<word.length;i++){
   glyphs[word[i]]?.forEach((bits,j)=>{
     for(let k=0;k<5;k++)if(bits&(16>>k))rect(i*6+k,j+y,1,1,y?shade:j===0?'#fff9de':tint,g)
   })
 }
}
function awardIcon(won){
 const g=$('resultIcon').getContext('2d');
 g.clearRect(0,0,40,24);
 const color=won?'#ffdb54':'#ff859d';
 const cup=['..aaaaaaaaaaaaaa..','..abbbbbbbbbbbca..','aaaaacccccccdaaaaa','accaacccccccdaacca','ac.aabcceccdda..ca','ac.aabceeeccda..ca','ac.aabceeeccda..ca','acc.aabeeecda..cca','.accaabccccdaacca.','..aa.aabbcdaa.aa..','.....aabbcdaa.....','......aabcaa......','.......abba.......','.......acda.......','......aaccaa......','....aabbbbccaa....','...aaaaaaaaaaaa...','...acccccccccda...','...aaaaaaaaaaaa...'];
 const heart=['..aaaaa....aaaaa..','.abbbbba..abbccca.','abbbccccaaccccccca','abbccccccceccccdda','abccccccceeccccdda','acccccccceeccccdda','accccccceecccccdda','acccccceeeeccccdda','.accccccccecccdda.','..accccccecccdda..','...accccecccdda...','....acceeccdda....','.....aceccdda.....','......aecdda......','.......adda.......','........aa........'];
 pixels(g,11,won?2:5,won?cup:heart,{a:won?'#9c4b1a':'#892c5a',b:'#fff6d2',c:color,d:won?'#f39828':'#ec426b',e:won?'#fffde0':'#131632'});
 for(const [x,y] of [[6,6],[34,4],[31,18],[9,17]]){
   rect(x-1,y,3,1,color,g);rect(x,y-1,1,3,color,g)
 }
}
function reportRun(){
 if(reported)return;
 reported=true;
 const result={...clearStatus(state),points:{...state.points},skin:options.skin??0,course:state.course,nearMisses:state.nearMisses,score:state.score,seconds:Math.round(state.elapsed-settings.start),won:state.mode==='won',stage:state.stage,combo:state.bestCombo,medals:awards(state)};
 standing=board.submit({...result,player});
 // Only completed scores count. A host may also supply an earlier best.
 const prior=best;
 best=Math.max(best,result.score,standing.top[0]?.score??0);
 if(result.score<=prior)standing={...standing,newRecord:false};
 options.onResult?.(result)
}
// Outside the game button so text entry, IME confirmation and Space never jump.
const entry=$('nameEntry'),input=$('rankName'),submitName=$('submitName');
let composing=false;
function entryStatus(message,disabled=false){
 setText($('entryStatus'),message);
 submitName.disabled=disabled;
}
function editName(){
 if(composing)return;
 input.value=Array.from(input.value).slice(0,12).join('');
 entryStatus('今回の名前（12文字まで）',!entryName(input.value))
}
function openEntry(){
 composing=false;
 entry.hidden=!(standing?.rank<=5&&standing.rename);
 if(entry.hidden)return;
 const player=standing.top[standing.rank-1].player;
 input.value=player==='Player 1'?'':entryName(player);
 editName()
}
function registerName(){
 if(entry.hidden||destroyed||paused||composing||!standing?.rename||!entryName(input.value))return;
 const change=standing.rename(input.value);
 standing={...standing,...change,newRecord:standing.newRecord&&change.newRecord};
 if(change.updated){
   input.value=standing.top[standing.rank-1].player;
   entryStatus(standing.persistent?'登録しました':'登録しました（今回のみ）',true)
 }else{
   entry.hidden=true;
   setText($('tip'),'順位が変わったため、名前を登録できませんでした。');
   $('tip').style.visibility='visible'
 }
 showScores(state.mode==='won');
 world.focus({preventScroll:true})
}
input.addEventListener('compositionstart',()=>{composing=true});
input.addEventListener('compositionend',()=>{composing=false;editName()});
input.addEventListener('input',editName);
input.addEventListener('focus',()=>input.select());
entry.addEventListener('keydown',e=>{
 e.stopPropagation();
 if(e.isComposing||composing||e.keyCode===229)return;
 if(e.key==='Enter'&&e.target===input){
   e.preventDefault();if(!e.repeat)registerName()
 }else if(e.key==='Escape'){
   e.preventDefault();openEntry();world.focus({preventScroll:true})
 }
});
submitName.onclick=registerName;
function goldCrown(g,x,y){
 pixels(g,x,y,['.......a.......','a.....aba.....a','aa....aba....aa','aba..abbba..aba','abbbaabbbaabbba','.abbbbbbbbbbba.','.accbbbcbbbcca.','..aaaaaaaaaaa..','..abbbbbbbbba..','..addddddddda..','..aaaaaaaaaaa..'],{a:'#88400b',b:'#ffda46',c:'#fff9ca',d:'#f79222'})
}
const details=$('detail');
function showPoints(){
 const rows=[['packets','パケット回収'],['near','ニアミス'],['servers','サーバー着地'],['gear','追加装備'],['cores','ボス攻撃'],['clear','クリア'],['lives','残りライフ'],['time','残り時間']];
 setText($('pointsTotal'),'合計　'+state.score.toLocaleString('ja-JP')+' pt');
 $('pointsList').replaceChildren(...rows.map(([key,label])=>{
   const row=document.createElement('div'),dt=document.createElement('dt'),dd=document.createElement('dd');
   dt.textContent=label;
   dd.textContent=state.points[key].toLocaleString('ja-JP')+' pt';
   row.append(dt,dd);return row
 }))
}
function showScores(won){
 const {rank,top,persistent}=standing;
 const {perfect,fullyEquipped}=clearStatus(state);
 const title=perfect?'PERFECT CLEAR':won?'STAGE CLEAR':'GAME OVER',gold='#ffde61',pink='#ff839d';
 const stamp=settings.ranked?(persistent?'':'今回のみ · '):'練習 · ';
 const course=letter(state.course)+' · '+stamp+levels[settings.difficulty]+' · '+resultTime(settings.duration-settings.start)+(settings.start%1?'.5':'')+' · 加速'+({60:'急速',90:'標準',120:'ゆっくり'})[settings.ramp];
 const place=rank===1?'第1位':rank<=10?'第'+rank+'位':'10位圏外';
 const target=rank<=1?null:top[Math.min(rank-2,4)];
 const gap=target?target.score-state.score:0;
 const note=rank===1?'★ 第1位 ★':place+(target?'　'+(rank>5?'5位':'上位')+'と'+(gap?gap.toLocaleString('ja-JP')+'点差':'同点'):'');
 const stats=resultTime(Math.round(state.elapsed-settings.start))+'　最大 '+state.bestCombo+' コンボ　ニアミス '+state.nearMisses+'回'+(state.blocks?'　防御 '+state.blocks+'回':'');
 const reason=won?(state.comeback?'逆転撃破！':'ボス撃破！')+'　残りライフ '+state.hp:state.reason;
 arcade.classList.toggle('clear',won);
 arcade.classList.toggle('perfect',perfect);
 if(perfect)goldCrown($('crown').getContext('2d'),0,0);
 showPoints();
 arcade.classList.toggle('record',!!standing.newRecord);
 if(standing.newRecord)marquee('recordTitle','NEW RECORD!','#ffdf58','#b95418');
 marquee('outcomeTitle',title,won?gold:pink,won?'#bb6027':'#9d3253');
 marquee('topTitle','TOP 5',gold,'#b26529');
 awardIcon(won);
 const set=(sel,txt)=>setText(arcade.querySelector(sel),txt);
 set('.courseTag',course);set('.resultPlace',note);set('.resultScore',state.score.toLocaleString('ja-JP')+' pt');
 set('.resultStats',stats);set('.resultReason',reason+(fullyEquipped?'　FULL EQUIPMENT':''));
 set('.continue b',won?'もう一度遊ぶ':'再挑戦');
 const list=arcade.querySelector('.entries');
 list.replaceChildren();
 const spoken=[];
 for(let i=0;i<5;i++){
   const row=top[i],mine=i+1===rank;
   const line=document.createElement('span');line.className='entry'+(mine?' mine':'')+(row?'':' empty');
   for(const value of [[ '1ST','2ND','3RD','4TH','5TH' ][i],row?.player??'—',row?(row.won?'★ ':'')+resultTime(row.seconds):'—',row?number(row.score):'—']){
     const cell=document.createElement('span');cell.textContent=value;line.append(cell)
   }
   if(row){
     const face=rankingFace(row.skin);
     const cell=/** @type {HTMLElement} */(line.children[1]);
     const text=document.createElement('b');text.textContent=row.player;
     cell.replaceChildren();cell.className='rankPlayer';cell.title=row.player;
     if(face)cell.append(face);
     cell.append(text)
   }
   if(row)spoken.push((i+1)+'位 '+(characterNames[row.skin]||'')+' '+row.player+' '+row.score+'点'+(row.won?' クリア':''));
   list.append(line)
 }
 const summary=(standing.newRecord?'NEW RECORD!　':'')+title+'。'+state.score+'点。'+note+'。'+stats+'。'+reason+(fullyEquipped?'。FULL EQUIPMENT':'')+'。'+course+'。'+spoken.join('。');
 world.setAttribute('aria-label',summary+'。'+(won?'もう一度遊ぶ':'再挑戦'));
}
const notice=$('notice'),bonus=root.querySelector('.bonus');
let lastMode='',lastWidth=0,retryAfter=0;
function setText(el,value){if(el.textContent!==value)el.textContent=value}
// Render one segment for each required core and update only on a hit.
const cores=$('coreMeter');
let shownHP=-1;
function bossMeter(active,rally){
 cores.hidden=!active;
 if(!active)return;
 if(!cores.childElementCount){
   for(let i=0;i<settings.target;i++)cores.append(document.createElement('i'))
 }
 cores.classList.toggle('rally',rally);
 if(state.bossHP===shownHP)return;
 shownHP=state.bossHP;
 Array.from(cores.children).forEach((node,i)=>node.classList.toggle('left',i<shownHP));
 cores.setAttribute('aria-valuenow',String(shownHP));
 cores.setAttribute('aria-valuemax',String(settings.target))
}
function hud(){
 showKit();
 const {mode,score,combo,bestCombo,shield,burst}=state;
 inner.classList.toggle('running',mode==='playing');
 setText($('score'),number(score));setText($('best'),number(Math.max(best,score)));
 bonus.hidden=mode!=='playing'||(!combo&&!shield&&!burst);
 setText($('chain'),combo?combo+' COMBO ×'+multiplier(state):'');
 setText($('effect'),[shield?'防御 1回':'',burst>0?'自動回収 '+Math.ceil(burst)+'s':''].filter(Boolean).join(' · '));
 const remaining=Math.max(0,Math.ceil(settings.duration-Math.max(settings.start,state.elapsed)));
 $('clock').classList.toggle('last',mode==='playing'&&remaining<=10);
 const timer=Math.floor(remaining/60)+':'+String(remaining%60).padStart(2,'0');
 setText($('clock'),timer);
 const code=$('courseCode');
 code.hidden=mode!=='playing'&&!(mode==='idle'&&settings.variant);
 if(!code.hidden)setText(code,letter(state.course));
 $('hearts').classList.toggle('hurt',state.reaction==='hit');
 setText($('hearts'),'♥'.repeat(state.hp)+'♡'.repeat(settings.lives-state.hp));
 const stage=state.stage;
 const rail=root.querySelector('.rail');
 if(rail.dataset.step!==String(stage)){
   rail.dataset.step=stage;delete rail.dataset.initialized;title();
   root.querySelector('.inner').classList.toggle('deep',stage!==0);
   rail.replaceChildren(...stageNames.map((name,i)=>{
    const shortcuts=!!options.onStage;
    const el=document.createElement(shortcuts?'button':'span');el.className=i===stage?'current':i<stage&&i>=settings.practice?'cleared':'';
    if(shortcuts){
      el.setAttribute('type','button');el.title=i?name+'から練習':'通しプレイに戻る';
      el.setAttribute('aria-label',el.title);el.onclick=()=>options.onStage(i);
    }
    el.textContent=(i<stage&&i>=settings.practice?'✓ ':i===stage?'▶ ':'')+name;return el
   }))
 }
 const incoming=warning(state);
 const labelMap={wall:'高い壁　2段ジャンプ',rov:'点検ロボット',pit:'工事中の穴',works:'工事区画',shot:'DDoS　低空に注意'};
 const callout=$('warning');
 callout.hidden=guide==='off'||mode!=='playing'||!incoming;
 if(guide!=='off'&&incoming){
   const left=eta(state,incoming),low=!isOverhead(incoming);
   const ready=left<=.57&&left>=.18;
   const text=needsDouble(incoming)?'高い壁　2段ジャンプ':incoming.kind==='anchor'?'錨の下を走る':!low?'DDoS　地上を走る':ready?'↑ ジャンプ':labelMap[incoming.kind];
   setText(callout,guide==='icon'?(needsDouble(incoming)?'↑↑':!low?'→':ready?'↑':'!'):text);
   callout.setAttribute('aria-label',text);
   callout.className=!low?'run':ready?'jump':incoming.kind==='shot'?'attack':'caution';
   if(low&&(left<.18||!needsDouble(incoming)&&state.height>25&&left<.4))callout.hidden=true;
 }
 const hint=stage===4?'ハッカーの攻撃を紫のコアで阻止　残り '+state.bossHP+' 個':state.storm?'Broadcast Storm　パケットの得点が2倍！':stage===1?'コーンの間の穴と工事柵はジャンプ。上空の赤い列は地上を走り抜けよう。':stage===2?'錨の下を走り、点検ロボットをジャンプで越えよう。':stage===3?'上段に着地して星を集めよう。高い壁は二段ジャンプ。':'空中でもう一度押すと二段ジャンプ。10コンボで自動回収！';
 const busy=mode==='playing'||state.finale>0;
 rail.classList.toggle('activeRun',busy);
 $('preview').hidden=!(options.onStage&&(hasIdea||settings.practice===4)&&mode==='idle');
 if(hasIdea)setText($('preview'),ideaAge===null?'お手本を見る':'見本を閉じる');
 if(lastMode!==mode||!rail.dataset.initialized){rail.dataset.initialized='1';for(const btn of rail.querySelectorAll('button'))if(btn.disabled!==busy)btn.disabled=busy;}
 const tip=$('tip');
 const lobby=options.onStage&&mode==='idle'&&stage===0;
 const intro=tryOn.size?'試着中です。ゲーム開始時に装備は外れます。':'区間名を押すと練習できます。装備は待機中に試着できます。';
 const safe=protectedLife(state);
 const status=safe?'最後のライフをあと'+Math.ceil(60-state.elapsed)+'秒間保護します。':hint;
 const rally=canRally(state);
 bossMeter(stage===4&&mode==='playing',rally);
 const caption=rally?'逆転チャンス！　最後の3個を連続で取るとコア＋1':
   stage===4?(state.comeback?'逆転撃破！　コア＋1':'紫のコア　'+(settings.target-state.bossHP)+' / '+settings.target):
   state.storm?['パケットの得点が2倍！','上下どちらかを回収。水色はさらに＋20点','波に合わせてジャンプ。パケットの得点が2倍！','3台すべてに着地すると合計850点！'][stage]:'';
 // Preserve the HUD height when the next obstacle enters or leaves the screen.
 const resultScreen=(mode==='won'&&!state.finale||mode==='lost'&&!state.impact&&!state.fall)&&!previewing;
 setText(tip,resultScreen?(settings.ranked?awards(state).join('  /  '):'練習の順位は今回のみで、保存されません。'):previewing?'撃破演出のプレビュー':mode==='won'||!$('preview').hidden?caption:lobby?intro:guide==='text'||safe?status:caption);
 if(hasIdea&&mode==='idle')setText(tip,ideaAge===null?stage===2?'錨と点検ロボットの練習':'浮遊サーバーの練習':stage===2?'錨の下を走り、点検ロボットを跳び越えます。':'上のサーバーを渡ると高得点。地上も進めます。');
 tip.style.visibility=tip.textContent?'visible':'hidden';
 if((stage===4||state.storm)&&mode!=='won'){
   bonus.hidden=false;
   setText($('chain'),rally?'LAST 3  '+state.finalChain+'/3':stage===4?'BOSS '+state.bossHP+' / '+settings.target:
      ['STORM ×2','SPLIT ×2','WAVE ×2','CLOUD ×2'][stage]);
   setText($('effect'),rally?'+1':burst>0?'回収 '+Math.ceil(burst)+'s':shield?'防御 1回':'');
 }
 if(!paused&&state.mode==='playing')options.onTick?.(Math.max(settings.start,state.elapsed),settings.duration);
 const finishing=state.finale>0||mode==='lost'&&(state.impact>0||state.fall>0);
 const done=mode==='done',lost=mode==='lost',won=mode==='won';
 if((lost||won)&&!previewing)reportRun();
 details.hidden=!resultScreen;
 if(!resultScreen)details.open=false;
 if(finishing){
   entry.hidden=true;
   notice.hidden=arcade.hidden=true;
   lastMode='reaction';
   if(state.finale>0){
     setText($('help'),state.comeback?'逆転撃破！':'ボス撃破！');$('help').previousElementSibling.style.visibility='hidden';
     world.setAttribute('aria-label','ボス撃破。ネットワークが復旧しました');
   }
   return
 }
 if(lastMode===mode && lastWidth===host.clientWidth)return;
 // Ignore the tail end of rapid jump inputs as the ranking comes into view.
 if(resultScreen&&lastMode!==mode){
   retryAfter=performance.now()+500;
   openEntry()
 }else if(!resultScreen)entry.hidden=true;
 lastMode=mode;lastWidth=host.clientWidth;
 notice.hidden=!done;
 arcade.hidden=!resultScreen;
 world.classList.toggle('hasResult',resultScreen);
 if(done){
   setText(notice.firstElementChild,'ロード完了');
   setText(notice.querySelector('small'),score+' pt　·　最大 '+bestCombo+' コンボ');
   setText($('why'),'処理が完了しました');
   setText($('medal'),awards(state).join('  /  '));
   setText(notice.lastElementChild,options.onReplay?'もう一度遊ぶ':'');
 }
 const label={idle:ideaAge!==null?'見本を閉じる':'スタート',playing:'ジャンプ',lost:'再挑戦',won:'もう一度遊ぶ',done:'もう一度遊ぶ'}[mode];
 const stopped=done&&!options.onReplay;
 world.disabled=stopped;
 world.setAttribute('aria-label',ideaAge!==null?'お手本を閉じる':stopped?'プレイ終了':'Packet Runner。'+label+'。空中でもう一度押すと二段ジャンプ');
 if(resultScreen)showScores(won);
 $('help').previousElementSibling.style.visibility=stopped?'hidden':'';
 setText($('help'),stopped?'プレイ終了':(host.clientWidth<=740?'タップで':'またはクリックで')+label);
}
function schedule(){
 if(!paused&&!frame&&!destroyed&&visible&&!document.hidden)frame=requestAnimationFrame(ms=>{try{loop(ms)}catch{paused=true;options.onError()}});
}
let due=renderClock();
function loop(ms){
 frame=0;
 if(destroyed||!visible||document.hidden)return;
 if(!due(ms,state.mode==='idle'&&ideaAge===null?30:60)){schedule();return}
 const dt=prev?Math.max(0,Math.min(settings.duration,(ms-prev)/1000)):0;
 prev=ms;
 const idle=state.mode==='idle';
 if(state.mode==='playing'||(idle&&!reduced.matches)){
   t+=dt;
   strideClock+=8*dt*(1+(idle||reduced.matches?0:1.6*lateBoost(state)));
 }
 if(idle&&!reduced.matches){

   dist+=dt*(ideaAge!==null?112:62);
   if(ideaAge!==null){
     ideaAge+=dt;
     if(ideaAge>=5.6){ideaAge=null;lastMode=''}
   }
 }
 if(!idle){
   const before=state.distance;
   advance(state,dt,W);
   dist+=state.distance-before;
   if(previewing&&!state.finale){
     Object.assign(state,newRun(settings));previewing=reported=false
   }
 }
 if(!waiting)hud();
 draw();
 if(state.mode==='playing'||state.lock>0||state.fall>0||(idle&&!reduced.matches))schedule();
 else prev=0;
}
// Local practice preview, isolated from job progress, results and storage.
$('preview').onclick=()=>{
 if(!options.onStage||state.mode!=='idle'||paused||destroyed)return;
 if(hasIdea){
   ideaAge=ideaAge===null?0:null;lastMode='';prev=performance.now();
   hud();schedule();return
 }
 if(settings.practice!==4)return;
 Object.assign(state,{mode:'won',speed:courseSpeed(state),bossHeight:F-bossFrame().level,bossHP:0,shield:true,gear:[...gearTypes],lock:FINALE_SECONDS,finale:FINALE_SECONDS,
   height:56,launchHeight:56,jumps:1,vy:0});
 previewing=reported=true;prev=performance.now();world.focus({preventScroll:true});hud();schedule()
};
function action(){
 if(destroyed||paused||state.lock>0||state.fall>0||performance.now()<retryAfter)return;
 if(ideaAge!==null){ideaAge=null;lastMode='';hud();schedule();return}
 if(state.mode==='done'){options.onReplay?.();return}
 if(!frames.length){pendingStart=true;return}
 if(state.mode!=='playing'&&state.lock<=0){entry.hidden=true;standing=null;prev=performance.now();reported=false;options.onStart?.()}
 const starting=state.mode!=='playing';
 tryOn.clear();jump(state);
 if(starting){
   details.open=false;details.hidden=true;
   state.course=settings.variant||nextCourse();
   arcade.classList.remove('record')
 }
 schedule();
}
// React to the press in the playfield. The native click still handles
// reveal, replay, keyboard activation and assistive technology.
let pressed=false;
function pointerDown(e){
 if(e.button!==0||!e.isPrimary)return;
 pressed=!waiting&&state.mode==='playing'&&!paused;
 if(pressed)action()
}
function activate(e){
 const handled=pressed&&e.detail>0;
 pressed=false;
 if(!handled)action()
}
function cancelPress(){pressed=false}
world.addEventListener('pointerdown',pointerDown);
world.addEventListener('pointercancel',cancelPress);
world.addEventListener('click',activate);
function keyboard(e){
 if(e.isComposing||e.altKey||e.ctrlKey||e.metaKey)return;
 if(e.code==='Space'||(!waiting&&e.code==='ArrowUp')||e.code==='Enter'){
   e.preventDefault();e.stopPropagation();if(!e.repeat)action()
 }
}
world.addEventListener('keydown',keyboard);
function visibility(){
 if(frame)cancelAnimationFrame(frame);
 frame=0;prev=0;due=renderClock();schedule()
}
const size=new ResizeObserver(()=>{if(!destroyed)try{resize()}catch{options.onError()}}),view=new IntersectionObserver(([entry])=>{
 visible=entry.isIntersecting;visibility()
});
size.observe(world);view.observe(host);
document.addEventListener('visibilitychange',visibility);
reduced.addEventListener('change',visibility);
try{resize();hud()}catch(error){size.disconnect();view.disconnect();document.removeEventListener("visibilitychange",visibility);reduced.removeEventListener("change",visibility);destroyed=true;cancelAnimationFrame(frame);throw error}
return {
 setPlayer(name){if(destroyed)return;player=name?.trim()||'Player 1'},
 pause(value){if(destroyed)return;paused=value;visibility()},
 setGuide(value){if(destroyed)return;guide=value==='text'||value==='icon'?value:'off';hud();schedule()},
 setDark(value){if(destroyed)return;night=value;root.querySelector('.inner').classList.toggle('night',value);title();schedule()},
 finish(){if(destroyed)return;ideaAge=null;previewing=false;finish(state);hud();schedule()},
 play:action,
 focus(){world.focus({preventScroll:true})},
 destroy(){
   if(destroyed)return;
   destroyed=true;cancelAnimationFrame(frame);
   size.disconnect();view.disconnect();
   document.removeEventListener('visibilitychange',visibility);
   reduced.removeEventListener('change',visibility);
   world.removeEventListener('pointerdown',pointerDown);
   world.removeEventListener('pointercancel',cancelPress);
   world.removeEventListener('click',activate);world.removeEventListener('keydown',keyboard);
   sprite.onload=sprite.onerror=null;frames.length=0;root.replaceChildren()
 }
}
}
