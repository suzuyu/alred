// Game time is independent of screen width and the host job clock.
export type RunMode = 'idle'|'playing'|'lost'|'won'|'done';
export type Settings = {duration?:number; difficulty?:number; ramp?:number; practice?:number;variant?:number};
export type Threat='wall'|'pit'|'works'|'shot'|'anchor'|'rov';
export const gearTypes=['helmet','jacket','shoes'] as const;
export type Gear=typeof gearTypes[number];
type Choice={taken:boolean};
export type Item={close?:boolean;bonus?:number;choice?:Choice;upper?:boolean;wavePhase?:number;coreNo?:number;route?:number;slot?:number;earned?:boolean;fromBoss?:boolean;gear?:Gear;x:number;h:number;kind:'mail'|'server'|'shield'|'core'|Threat;rate?:number;used?:boolean;span?:number;passed?:boolean};
type Pulse={x:number;h:number;life:number;label:string;color:string};
export const RUNNER_VERSION='v20';
export const SCORE_VERSION='v18';
export const FINALE_SECONDS=2.6;
export const stageNames=['街中','データセンター','海底ケーブル','クラウド','ボス戦'];
export const levels=['やさしい','標準','むずかしい'];
export function configure(input:Settings={}){
 const duration=[60,180,240,270,300].find(n=>input.duration===n)??60;
 const difficulty=[0,1,2].find(n=>input.difficulty===n)??1;
 const ramp=[60,90,120].find(n=>input.ramp===n)??90;
 const practice=[0,1,2,3,4].find(n=>input.practice===n)??0;
 const bossAt=duration===60?40:duration-30;
 const variant=[0,1,2,3].find(n=>n===input.variant)??0;
 return {duration,difficulty,ramp,practice,variant,bossAt,start:practice*bossAt/4,
  ranked:!practice,lives:duration===60?1:[6,4,3][difficulty],target:(duration===60?[6,9,11]:[9,14,15])[difficulty]};
}
export function newRun(input:Settings={}) {
 const config=configure(input);
 return {
  config,course:config.variant||1,nearMisses:0,points:{packets:0,near:0,servers:0,gear:0,cores:0,clear:0,lives:0,time:0},layout:null as Gate[]|null,mode:'idle' as RunMode,score:0,bestCombo:0,combo:0,shield:false,
  gear:[] as Gear[],lostGear:[] as Gear[],gearIndex:0,fullKit:false,
  hp:config.lives,damage:0,blocks:0,impact:0,reaction:'' as ''|'hit'|'block'|'safe',guard:0,packets:0,stormPackets:0,
  height:0,vy:0,jumps:0,support:null as Item|null,stars:0,routeCount:0,routeHits:0,activeRoute:0,distance:0,speed:140,elapsed:config.start,
  fall:0,queued:0,gate:0,nextGate:config.start+2.25,stage:config.practice,storm:false,cleared:0,
  bonusStage:config.practice,coreMisses:0,finalChain:0,comeback:false,bossHeight:45,bossHP:config.target,bossFlash:0,finale:0,launchHeight:0,bossTurn:0,reason:'',items:[] as Item[],
  pulses:[] as Pulse[],lock:0,burst:0
 };
}
// All three layouts appear once per cycle. Avoid back-to-back repeats.
export function coursePicker(random:()=>number=Math.random){
 let pool:number[]=[],last=0;
 return ()=>{
   if(!pool.length)pool=[1,2,3];
   const available=pool.filter(n=>n!==last);
   last=available[Math.floor(random()*available.length)];
   pool.splice(pool.indexOf(last),1);
   return last
 }
}
export type Run=ReturnType<typeof newRun>;
export const protectedLife=(s:Run)=>s.config.duration>60 && s.config.ranked && s.elapsed<60 && s.hp===1;
export const multiplier=(s:Run)=>s.combo>=10?3:s.combo>=5?2:1;
export function pressure(s:Run,time=s.elapsed){
 const {ramp,bossAt,difficulty}=s.config;
 const a=Math.min(1,time/bossAt);
 return Math.max(0,Math.min(1.1,.25*a+.75*Math.min(1,time/(ramp*1.7*bossAt/240))+(difficulty-1)*.16));
}
// The 3-minute course has two distinct accelerations, separated by the zone change.
const smooth=(p:number)=>{const v=Math.min(1,Math.max(0,p));return v*v*(3-2*v)};
export function lateBoost(s:Run,time=s.elapsed){
 if(s.config.duration!==180)return 0;
 return .12*smooth((time-90)/20)+.12*smooth((time-115)/20);
}
export function courseSpeed(s:Run,time=s.elapsed){
 const extra=lateBoost(s,time);
 return (132+96*pressure(s,time))*(1+extra);
}
// A narrow playfield still needs enough flight time after the visible launch.
export const bossRate=(speed:number)=>Math.min(1.14,300/speed);
export function aimHeight(time:number,lane:number,secondsLeft:number){
 const hover=45+9*Math.sin(time*3.25);
 // Hold the port on the chosen lane throughout all supported launch windows.
 const lock=smooth((1.58-secondsLeft)/.25)*smooth((secondsLeft-.1)/.23);
 return hover+(lane-hover)*lock;
}
export function launcher(width:number,playerX:number,speed:number){
 const unit=width<290?1.5:2;
 // Cap the travel distance on large screens to allow time to get into position.
 const x=Math.round(Math.min(width*.85,width-18*unit-5,playerX+speed*bossRate(speed)*1.10+13*unit));
 return {unit,x,port:x-Math.round(13*unit)}
}
function pulse(s:Run,x:number,h:number,label:string,color:string) {
 s.pulses.push({x,h,label,color,life:.56});
}
export const LANDING_BUFFER=.10;
export function jump(s:Run) {
 if(s.mode==='done'||s.lock>0||s.fall>0)return;
 if(s.mode!=='playing'){
   Object.assign(s,newRun(s.config));
   s.mode='playing';
   // A brief safe runway precedes the actual practice section.
   if(s.config.practice>0&&s.config.practice<4)s.elapsed-=.6;
   s.speed=courseSpeed(s);
   for(let i=0;i<3;i++)s.items.push({x:s.speed*(.23+i*.18),h:i===1?70:56,kind:'mail'});
 }
 if(s.jumps===2){
   // After a double jump the floor and floating platforms use the same
   // input window. Only landing can spend the queued press.
   if(s.vy<0)s.queued=LANDING_BUFFER;
   return;
 }
 s.queued=0;s.support=null;
 if(s.jumps===1){
   pulse(s,0,s.height+1,'','#79edff');
   s.vy=Math.sqrt(2*680*Math.min(Math.max(35,96-s.height),Math.max(0,110-s.height)));
 }else s.vy=Math.min(276,Math.sqrt(2*680*(110-s.height)));
 s.jumps++;
}
export function finish(s:Run) {
 s.mode='done';s.finale=0;s.bossFlash=0;s.pulses=[];s.lock=0;s.impact=0;s.reaction='';s.fall=0
}
function credit(s:Run,category:keyof Run['points'],value:number){
 s.points[category]+=value;s.score+=value
}
export function clearStatus(s:Run){
 const won=s.mode==='won';
 return {perfect:won&&s.damage===0,fullyEquipped:won&&gearTypes.every(part=>s.gear.includes(part))}
}
function end(s:Run,won:boolean,reason:string){
 s.mode=won?'won':'lost';s.lock=.45;s.reason=reason;
 if(won){
   credit(s,'clear',2000);credit(s,'lives',s.hp*250);
   credit(s,'time',Math.ceil(Math.max(0,s.config.duration-s.elapsed))*20);
   s.launchHeight=s.height;
   s.lock=s.finale=FINALE_SECONDS;
   s.items=[];s.pulses=[];s.bossFlash=s.impact=s.burst=s.queued=0;s.reaction='';
 }
}
function isStorm(s:Run,at:number) {
 const block=s.config.bossAt/4;
 return at<s.config.bossAt && at%block>=block-Math.min(6,block*.25);
}
// One independent choice per encounter. High packets pass above a running cat.
type EventKind=Threat|'overhead'|'tower'|'route';
const courses:EventKind[][]=[
 ['wall','works','overhead','wall','works','shot','wall','overhead','works','shot','wall','overhead'],
 ['pit','works','overhead','pit','tower','shot','works','overhead','tower','pit'],
 ['anchor','rov','shot','overhead','rov','anchor','rov','shot','tower','overhead'],
 ['route','shot','tower','overhead','wall','shot','overhead','tower','shot'],
 ['shot','overhead','shot','wall','overhead','shot','overhead','wall','shot','overhead','shot','wall']
];
// The short practice keeps its 20-second pattern. All 30-second battles
// have 12 packet volleys + 4 high walls. The last three volleys are unbroken.
const fullBoss:EventKind[]=[
 'shot','overhead','wall','shot','shot',
 'overhead','wall','overhead','shot','wall',
 'shot','overhead','wall','shot','overhead','shot'
];
export function bossInterval(duration:number,index:number){
 if(duration===60)return (20-2.6)/11;
 // First wave at 2.25, final wave at 29.65 (four, five and six gaps).
 return index<4?2.1:index<9?1.85:1.625
}
export const isThreat=(o:Item)=>o.kind==='wall'||o.kind==='works'||o.kind==='pit'||o.kind==='shot'||o.kind==='anchor'||o.kind==='rov';
export const isOverhead=(o:Item)=>o.kind==='anchor'||o.kind==='shot'&&o.h>40;
export const needsDouble=(o:Item)=>o.kind==='wall'&&o.h>60;
export const eta=(s:Run,o:Item)=>o.x/((o.rate||1)*s.speed);
export function warning(s:Run){
 return s.items.find(o=>!o.used&&!o.passed&&isThreat(o)&&(o.kind!=='wall'||needsDouble(o))&&eta(s,o)<=1.07&&o.x>=-5);
}
// Each server is a one-way platform. The floor lane never requires a jump.
function route(s:Run,x:number,bonus=false){
 const route=++s.routeCount;
 const heights=[52,76,54];
 for(let slot=0;slot<3;slot++){
   const short=bonus&&s.config.duration===60;
   const cx=x+s.speed*slot*(short ? .70 : 1);
   s.items.push({kind:'server',route,slot,bonus:bonus?3:undefined,x:cx,h:heights[slot],span:Math.min(132,Math.max(88,s.speed*.49))});
   for(const dt of (short?[-.17,0,.17]:[-.28,0,.28]))s.items.push({kind:'mail',x:cx+s.speed*dt,h:14,route,slot,bonus:bonus?3:undefined})
 }
}
// A storm is a fixed, damage-free phrase independent of the last obstacle.
// Estimate travel with Simpson's rule so acceleration doesn't shift the split.
function scheduleStorm(s:Run){
 const stage=s.bonusStage;
 if(stage>=4)return;
 const short=s.config.duration===60,span=short?2.5:6;
 const start=(stage+1)*s.config.bossAt/4-span;
 if(start-s.elapsed>3.8)return;
 s.bonusStage++;
 if(stage===0)return; // Keep the street's original arcs and spacing.
 const at=(offset:number)=>{
   const dt=start+offset-s.elapsed;
   return dt*(s.speed+4*courseSpeed(s,s.elapsed+dt/2)+courseSpeed(s,start+offset))/6
 };
 const packet=(offset:number,h:number,extra:Partial<Item>={})=>
   s.items.push({kind:'mail',bonus:stage,x:at(offset),h,...extra});
 if(stage===1){
   // Each vertical pair shares one pickup. Taking the upper path is worth more.
   for(let n=0;n<(short?1:4);n++){
     for(let j=-1;j<=1;j++){
       const choice={taken:false},time=(short?1.50:1.28+n*1.32)+j*.20;
       packet(time,14,{choice});
       packet(time,j===0?70:56,{choice,upper:true});
     }
   }
 }else if(stage===2){
   // One-second swells. The same height drives drawing and collisions.
   for(let j=0;j<(short?9:27);j++){
     const phase=j*Math.PI/3;
     packet(.86+j*.18,42-28*Math.cos(phase),{wavePhase:phase});
   }
 }else{
   // Jump through the platforms from below or stay on the safe floor.
   if(!short)for(const dt of [1.02,1.25,1.48,4.52,4.75,4.98,5.21,5.44])packet(dt,14);
   route(s,at(short ? .90 : 2),true)
 }
}
export const coreCount=(s:Run)=>s.config.duration===60?12:16;
export const canRally=(s:Run)=>s.stage===4&&s.mode==='playing'&&
 s.coreMisses===coreCount(s)-s.config.target+1&&s.bossHP===4-s.finalChain;
type Gate={stage:number;time:number;gap:number;kind:Threat|'overhead'|'route'|'arc';
 tower?:boolean;wide?:boolean;high?:boolean;shield?:boolean};
// Plan the canonical inventory once. Rearrange whole encounters, including
// recovery time and pickups, rather than rolling an obstacle at each frame.
export function planCourse(s:Run){
 const {bossAt,duration}=s.config;
 const layout:Gate[]=[];
 let time=2.25,pattern=0,plannedStage=-1,index=0;
 while(time<duration-.18){
  const boss=time>=bossAt,i=index++,d=pressure(s,time);
  const stage=Math.min(4,Math.floor(time*4/bossAt));
  const stageStart=stage*bossAt/4;
  if(time>bossAt-1.2 && time<bossAt+2.249){time=bossAt+2.25;continue}
  if(!boss && time<stageStart+1.65){time=stageStart+1.65;continue}
  const shortApproach=duration===60&&stage===3&&time>=bossAt-3.05;
  if(!boss && (isStorm(s,time)||shortApproach)){
   if(stage===0)layout.push({stage,time,kind:'arc',gap:1.1});
   time+=1.1;continue
  }
  if(plannedStage!==stage){pattern=0;plannedStage=stage}
  const plan=boss&&duration!==60?fullBoss:courses[stage];
  const n=pattern++,planned=plan[n%plan.length],difficulty=s.config.difficulty;
  if(planned==='route'&&time+3<stageStart+bossAt/4){
    layout.push({stage,time,kind:'route',gap:3.88});time+=3.88;continue
  }
  const type=planned==='route'?'shot':planned==='tower'?'wall':planned;

  const overhead=type==='overhead'||type==='anchor';
  const tower=difficulty>0&&(planned==='tower'||boss&&type==='wall'||difficulty===2&&stage>0&&type==='wall');
  const wide=type==='wall'&&!tower&&d>.35&&i%3===2;
  const high=type==='wall'&&(boss||d>.62 && i%4===2);
  const shield=!boss&&!overhead&&!tower&&(difficulty===0?n%6===1:n===1&&(difficulty===1||stage<3));
  // The next decision can be an early takeoff for a three-brick barrier.
  const tight=stage>0&&difficulty>0;
  const gap=boss?bossInterval(duration,n):Math.max(
    shield?1.78:tower?1.58:overhead?1.45:1.33,
    2.48-1.17*d+(tight?[-.32,.12,-.23,.25,-.36,.04][i%6]:[.08,-.08,.18,-.15,.26,-.03][i%6]));
  layout.push({stage,time,gap,kind:type,tower,high,wide,shield});
  time+=gap;
  if(!boss&&time>bossAt-1.2)time=bossAt+2.25
 }
 if(s.course===1)return layout;
 // The platform sections and bonus windows stay in place. The first
 // encounter in each city run is the familiar warm-up.
 for(let stage=0;stage<4;stage++){
   const zone=layout.filter(g=>g.stage===stage&&g.kind!=='arc');
   // The 10-second practice zone sometimes has only a route and one shot.
   // Shift both together so the same two recovery windows remain available.
   if(duration===60&&stage===3){
     for(const gate of zone)gate.time-=s.course===2 ? .13 : .26;
     continue
   }
   let start=stage===0?1:0;
   while(start<zone.length){
     if(zone[start].kind==='route'){start++;continue}
     let end=start+1;
     while(end<zone.length&&zone[end].kind!=='route')end++;
     const slots=zone.slice(start,end);
     // Leave the final approach to the bonus unchanged on long routes.
     if(end===zone.length&&slots.length>4)slots.pop();
     let at=slots[0].time;
     const group=slots.map(g=>({...g}));
     for(let j=0;j<group.length;j+=5){
       const chunk=group.slice(j,j+5);
       const n=chunk.length;
       const order=(s.course===2?[2,4,1,3,0]:[3,1,0,4,2]).filter(i=>i<n);
       if(n===2&&s.course===2)order.splice(0,2,1,0);
       for(let k=0;k<n;k++){
         const source=chunk[order[k]];
         Object.assign(slots[j+k],source,{time:at});
         at+=source.gap
       }
     }
     if(duration===60&&stage===0&&s.course===3&&slots.length<=2)
       for(const gate of slots)gate.time-=.18;
     start=end;
   }
 }
 // Only swap packet heights in the boss encounter. The high walls,
 // acceleration, number of cores and final recovery sequence stay fixed.
 const fight=layout.filter(g=>g.stage===4);
 const shots=fight.slice(0,-3).filter(g=>g.kind!=='wall');
 for(const gap of new Set(shots.map(g=>g.gap))){
   const wave=shots.filter(g=>g.gap===gap),lanes=wave.map(g=>g.kind);
   const shift=s.course===2?1:2;
   wave.forEach((g,i)=>{g.kind=lanes[(i+shift)%lanes.length]})
 }
 return layout
}
const LOOKAHEAD=3.8;
function generate(s:Run){
 scheduleStorm(s);
 if(s.nextGate>s.elapsed+LOOKAHEAD+1e-8)return;
 if(!s.layout){
   // Keep the absolute full-run clock, shuffle groups and equipment cycle.
   const plan=planCourse(s);
   s.layout=plan.filter(g=>g.stage>=s.config.practice);
   if(s.config.practice){
     s.gearIndex=plan.filter(g=>g.stage<s.config.practice&&g.shield).length;
     // Recreate already incoming items at their original spawn speed, including
     // the distance travelled during the end of the preceding acceleration.
     const entry=s.elapsed,prior=s.items;
     s.items=[];
     for(let n=LOOKAHEAD*120;n>0;n--){
       s.elapsed=entry-n/120;s.speed=courseSpeed(s);
       spawnGates(s,s.layout);
       const dx=courseSpeed(s,s.elapsed+1/120)/120;
       for(const o of s.items)o.x-=dx*(o.rate||1)
     }
     s.elapsed=entry;s.speed=courseSpeed(s);s.items=prior.concat(s.items)
   }
 }
 spawnGates(s,s.layout)
}
function spawnGates(s:Run,layout:Gate[]){
 const {bossAt}=s.config;
 while(s.gate<layout.length&&layout[s.gate].time<=s.elapsed+LOOKAHEAD+1e-8){
  const {time,stage,kind:type,gap,tower,wide,high,shield}=layout[s.gate++];
  const x=(time-s.elapsed)*s.speed,boss=stage===4;
  if(type==='arc'){
   for(let j=0;j<5;j++)s.items.push({kind:'mail',bonus:0,x:x+s.speed*j*.18,h:[16,46,68,46,16][j]});
   continue
  }
  if(type==='route'){route(s,x);continue}
  if(boss)s.bossTurn++;
  const overhead=type==='overhead'||type==='anchor',rocket=type==='overhead'||type==='shot';
  if(rocket){
    // A train of packets is a single hitbox and cannot change lanes.
    const rate=boss?bossRate(courseSpeed(s,bossAt)):1.14;
    s.items.push({kind:'shot',fromBoss:boss,x:x*rate,rate,h:overhead?59:14});
  }else{
    const h=type==='pit'?0:type==='works'?28:type==='anchor'?45:type==='rov'?33:tower?72:high?40:wide?30:24;
    s.items.push({kind:type,x,h,span:wide?2:1});
  }
  if(tower){
    for(const [dt,h] of [[-.37,59],[-.2,86],[.2,99]])s.items.push({kind:'mail',x:x+dt*s.speed,h});
    if(!boss)s.items.push({kind:'mail',x,h:108})
  }else for(let j=-1;j<=1;j++){
   if(boss&&!j)continue;
   s.items.push({kind:'mail',x:x+j*s.speed*.19,h:overhead?15:j===0?70:56});
  }
  if(boss)s.items.push({kind:'core',coreNo:s.bossTurn,x:x+(high&&!tower?s.speed*.15:0),h:tower?107:overhead?15:high?103:70});
  else if(shield){
    // Rotate on actual pickup opportunities, skipping overhead attacks.
    const gear=gearTypes[s.gearIndex++%gearTypes.length];
    s.items.push({kind:'shield',gear,x:x+s.speed*.25,h:106});
  }
  else if(gap>1.44)for(const delay of [-.10,.10])
   s.items.push({kind:'mail',x:x+s.speed*(gap/2+delay),h:16});
 }
 s.nextGate=layout[s.gate]?.time??Infinity
}
export const NEAR_POINTS=50;
function checkThreat(s:Run,o:Item){
 const reach=o.kind==='anchor'?31:o.kind==='rov'?27:o.kind==='pit'?21:o.kind==='shot'?24:o.span===2?29:17;
 if(Math.abs(o.x)<reach){
   const clearance=o.kind==='anchor'?o.h-23-s.height:o.kind==='pit'?s.height-.1:
     o.kind==='shot'?Math.abs(o.h-(s.height+14))-18:s.height-(o.h-4);
   if(clearance<0){collide(s,o);return}
   if(clearance<=5&&s.height>0&&!s.guard&&!s.fall)o.close=true;
 }else if(o.x < -reach){
   s.cleared++;o.passed=true;
   if(o.close){
     s.nearMisses++;credit(s,'near',NEAR_POINTS);
     pulse(s,26,Math.min(124,Math.max(64,s.height+47)),'NEAR +'+NEAR_POINTS,'#6dffea')
   }
 }
}
function collide(s:Run,o:Item){
 if(o.kind==='pit')o.passed=true;else o.used=true;
 if(s.shield){
   s.blocks++;s.lostGear=s.gear;s.gear=[];
   s.shield=false;s.impact=.36;s.reaction='block';
   pulse(s,8,Math.min(137,s.height+49),'BLOCK','#c8faff');return
 }
 if(s.guard>0)return;
 if(o.kind==='pit'){
   s.fall=.56;s.height=0;s.vy=0;s.jumps=0;s.queued=0;
 }
 s.impact=.36;s.guard=.72;s.combo=0;s.burst=0;
 if(protectedLife(s)){
  s.reaction='safe';pulse(s,8,51,'SAFE','#70ebff');return
 }
 s.reaction='hit';s.damage++;s.hp--;
 pulse(s,7,Math.min(135,s.height+60),'-1 HP','#ff939a');
 if(s.hp===0)end(s,false,o.kind==='pit'?'工事中の床下に落下しました':o.kind==='works'?'工事柵に衝突しました':o.kind==='shot'?'攻撃パケットに当たりました':o.kind==='anchor'?'錨にぶつかりました':o.kind==='rov'?'点検ロボットにぶつかりました':needsDouble(o)?'高い壁は二段ジャンプで越えられます':'ファイアウォールに衝突しました');
}
function collect(s:Run,o:Item) {
 o.used=true;
 if(o.kind==='core'){
  s.launchHeight=s.height;s.bossHP--;s.bossFlash=.32;credit(s,'cores',200);
  pulse(s,4,s.height+26,'HIT +200','#f9a6ff');
  const total=coreCount(s);
  if(o.coreNo&&o.coreNo>total-3)s.finalChain++;
  // Only the final three actual cores qualify. No extra pickup points.
  if(o.coreNo===total&&s.finalChain===3&&s.bossHP===1){
    s.bossHP=0;s.comeback=true
  }
  if(s.bossHP===0)end(s,true,s.comeback?'逆転撃破！':'攻撃を遮断しました');
 }else if(o.kind==='shield'){
  const part=o.gear??'helmet';
  const fresh=!s.gear.includes(part),extra=s.shield;
  if(fresh)s.gear.push(part);
  if(extra)credit(s,'gear',50);
  const complete=fresh&&s.gear.length===gearTypes.length;
  if(complete)s.fullKit=true;
  s.shield=true;
  pulse(s,0,Math.min(135,s.height+46),complete?'SET +50':extra?'+50':'GEAR UP','#b4f4ff')
 }else{
  s.packets++;s.combo++;if(s.storm)s.stormPackets++;
  s.bestCombo=Math.max(s.combo,s.bestCombo);
  const value=10*multiplier(s)*(s.storm?2:1)+(o.upper?20:0);
  credit(s,'packets',value);
  const trigger=s.burst<=0&&s.combo%10===0;
  if(trigger)s.burst=4;
  pulse(s,5,s.height+26,trigger?'MAGNET':'+'+value,o.upper?'#8cfaff':'#ffda52');
 }
}
function land(s:Run,pad:Item){
 s.height=pad.h;s.vy=0;s.jumps=0;s.support=pad;
 if(!pad.earned){
   pad.earned=true;
   s.stars++;
   if(s.activeRoute!==pad.route){s.activeRoute=pad.route??0;s.routeHits=0}
   // Count only stars from this group, including when a previous first pad was skipped.
   const complete=pad.slot===2&&s.routeHits===2;
   const value=complete?(pad.bonus===3?550:350):150;
   s.routeHits++;credit(s,'servers',value);
   pulse(s,6,pad.h+40,(complete?'3 STARS ':'')+'+'+value,'#ffed87')
 }
 if(s.queued>0)jump(s)
}
function step(s:Run,dt:number) {
 s.elapsed+=dt;
 const {bossAt,duration}=s.config;
 s.stage=Math.max(s.config.practice,Math.min(4,Math.floor(s.elapsed*4/bossAt)));
 s.storm=s.elapsed>=s.config.start&&isStorm(s,s.elapsed);
 s.speed=courseSpeed(s);
 for(const k of ['burst','impact','guard','bossFlash','fall','queued'] as const)s[k]=Math.max(0,s[k]-dt);
 if(!s.impact&&s.reaction){s.reaction='';s.lostGear=[]}
 const dx=s.speed*dt;
 s.distance+=dx;
 for(const p of s.pulses){p.life-=dt;p.x-=dx*.15;p.h+=dt*25}
 if(s.pulses.length)s.pulses=s.pulses.filter(p=>p.life>0);
 for(const o of s.items){
   o.x-=dx*(o.rate||1);
   if(o.wavePhase!==undefined)o.h=42-28*Math.cos(o.wavePhase)+5*Math.sin(s.elapsed*4-o.wavePhase);
 }
 if(s.support&&Math.abs(s.support.x)>(s.support.span??0)/2+5){
   s.support=null;s.jumps=1;s.vy=0
 }
 if(s.jumps){
  const before=s.height;
  s.height+=s.vy*dt-340*dt*dt;s.vy-=680*dt;
  if(s.vy<0){
   const pad=s.items.find(o=>o.kind==='server'&&before>=o.h&&s.height<=o.h&&Math.abs(o.x)<=(o.span??0)/2+5);
   if(pad)land(s,pad)
  }
  if(s.height<=0){s.height=0;s.vy=0;s.jumps=0;if(s.queued>0)jump(s)}
 }
 for(const o of s.items){
  if(o.used||o.passed||o.kind==='server')continue;
  if(isThreat(o)){
   checkThreat(s,o);
  }else if(s.fall>0){
   if(o.x<0)o.used=true;
  }else{
   if(o.choice?.taken){o.used=true;continue}
   const lane=!o.choice||!!o.upper===(s.height>=24);
   const magnet=o.kind==='mail'&&s.burst>0&&lane&&(!o.route||s.height<18);
   if(lane&&Math.abs(o.x)<(magnet?32:19) && (magnet||Math.abs(o.h-s.height-14)<18)){
     if(o.choice)o.choice.taken=true;
     collect(s,o)
   }else if(o.x < -19){
     if(o.kind==='core')s.coreMisses++;
     if(o.kind==='mail'&&!o.route&&(!o.choice||o.upper))s.combo=0;
     o.used=true
   }
  }
  if(s.mode!=='playing')return;
 }
 s.items=s.items.filter(o=>o.x>-160 && !o.used);
 generate(s);
 if(s.stage===4){
   const shot=s.items.find(o=>o.fromBoss&&!o.used&&o.x>0);
   s.bossHeight=aimHeight(s.elapsed-bossAt,shot?.h??45,shot?eta(s,shot):Infinity)
 }
 if(s.elapsed>=duration-1e-7){s.elapsed=duration;end(s,false,'時間切れ 残りコア '+s.bossHP+' 個')}
}
export function advance(s:Run,seconds:number,_width=410) {
 s.lock=Math.max(0,s.lock-seconds);
 if(s.mode==='won'&&s.finale>0){
   // The result has already been scored. Only finish the cat's airborne arc.
   const dt=Math.min(s.finale,seconds);
   s.finale=s.lock;
   s.height=Math.max(0,s.height+s.vy*dt-340*dt*dt);
   s.vy-=680*dt;
   if(!s.height)s.jumps=s.vy=0;
 }
 if(s.mode==='lost'){
   s.fall=Math.max(0,s.fall-seconds);
   s.impact=Math.max(0,s.impact-seconds);
   if(!s.impact&&s.reaction){s.reaction='';s.lostGear=[]}
   for(const p of s.pulses){p.life-=seconds;p.h+=seconds*25}
   s.pulses=s.pulses.filter(p=>p.life>0);
 }
 while(seconds>0 && s.mode==='playing'){
  const dt=Math.min(seconds,1/120);step(s,dt);seconds-=dt;
 }
}
export function awards(s:Run){
 return [s.fullKit?'DC Ready':'',s.bestCombo>=10?'BGP Established':'',s.stormPackets>=10?'Storm Chaser':'',
 s.mode==='won'?'EVPN Converged':'',s.mode==='won'&&!s.damage?'Zero Packet Loss':''].filter(Boolean);
}


// Keep fractional frame time across 90, 120 and 144 Hz displays.
export function renderClock(){
 let target=0,period=0;
 return (ms:number,hz:number)=>{
   const next=1000/hz;
   if(period!==next){period=next;target=ms}
   if(ms+.6<target)return false;
   target+=period*(1+Math.floor((ms+.6-target)/period));
   return true
 }
}
