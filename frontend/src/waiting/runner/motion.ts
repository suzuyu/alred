// Only the camera changes with the available width. Keep the ground and
// projectile speeds in game coordinates, including at narrow embed widths.
export function camera(width:number,height:number,waiting=false){
 const minScale=Math.min(1.30,Math.max(1,width/336));
 const scale=waiting?height/118:Math.min(2.1,height/179,Math.max(minScale,width/410));
 const w=Math.max(180,Math.round(width/scale));
 return {w,h:waiting?118:Math.max(179,Math.round(height/scale)),playerX:Math.floor(w*(waiting?.5:.15))}
}

// Display-only: the loading mascot has no run state, collisions or score.
export function waitingLeap(seconds:number,reduceMotion=false){
 const age=seconds%10;
 if(reduceMotion||seconds<10||age>1.6)return {height:0,air:false,second:false};
 // Share the gameplay launch velocity and gravity. Let the first hop start
 // descending before the second kick, so both arcs are visible at small sizes.
 const kick=.53,first=(t:number)=>276*t-340*t*t,base=first(kick);
 const second=age>=kick,t=age-kick;
 const h=second?base+Math.sqrt(1360*(96-base))*t-340*t*t:first(age);
 return {height:Math.max(0,h),air:h>0,second:second&&h>0}
}

// Loading animations use their own clock. Draw each action once before
// refilling the pool, and avoid an immediate repeat across pool boundaries.
type RareAction='box'|'ball'|'yarn'|'carrot'|'cable';
type IdleAction=RareAction|'stretch'|'wash'|'swat'|'wag'|'bow'|'sniff'|'ears'|'look'|'hops'|'leap';
export function waitingDirector(skin=0,rng:()=>number=Math.random){
 const moves:IdleAction[]=skin===1?['wag','bow','sniff']:skin===3?['ears','look','hops']:['stretch','wash','swat'];
 const special:RareAction=(['box','ball','yarn','carrot'] as const)[skin]??'box';
 let pool:IdleAction[]=[],previous:IdleAction='leap',slot=0,rare:RareAction|null=null;
 return (seconds:number,reduced=false)=>{
   const turn=Math.floor(seconds/10);
   if(reduced||turn<1)return null;
   if(turn!==slot){
     slot=turn;
     const roll=rng();
     // Reserve 8% of slots. Never consume the normal bag or chain rare events.
     if(!rare&&roll>=.92){
       rare=roll<.98?special:'cable'
     }else{
       const pick=rare?roll:roll/.92;
       rare=null;
       if(pool.length===0)pool=[...moves,'leap'];
       const candidates=pool.filter(m=>m!==previous);
       previous=candidates[Math.floor(pick*candidates.length)];
       pool.splice(pool.indexOf(previous),1)
     }
   }
   return waitingMotion(rare??previous,seconds%10)
 }
}
export function waitingMotion(kind:IdleAction,age:number){
 if(age<0||age>=2.4)return null;
 if(kind==='cable'||kind==='box'||kind==='yarn'||kind==='ball'||kind==='carrot'){
   const arc=(start:number,span:number,peak:number)=>{
     const u=Math.min(1,Math.max(0,(age-start)/span));
     return 4*peak*u*(1-u)
   };
   const height=kind==='cable'?arc(.68,.98,37):kind==='box'?arc(.25,.60,25)+arc(1.53,.62,25):
     kind==='yarn'?arc(.76,.56,13):arc(.32,.48,10);
   const stopped=kind==='box'&&age>.55&&age<1.84;
   return {kind,age,rare:true,height:height+(stopped?4:0),pose:height?2:stopped?0:undefined,pace:stopped?0:kind==='yarn'?1.38:1}
 }
 if(kind==='leap'){
   const leap=waitingLeap(10+age);
   if(!leap.air)return null;
   return {kind,age,pace:1,height:leap.height*.65,pose:leap.second?5:2}
 }
 if(kind==='hops'){
   // Distinct take-off, extension and landing for each bound.
   let local=age;
   for(const [length,peak] of [[.48,14],[.62,26],[.78,42]]){
     if(local<length){
       const u=local/length;
       return {kind,age,pace:1,height:4*peak*u*(1-u),pose:u<.14?1:u<.55?2:u<.86?3:4}
     }
     local-=length;
     if(local<.1)return {kind,age,pace:1,height:0,pose:5};
     local-=.1
   }
   return null
 }
 const pace=1-Math.min(1,age/.18,(2.4-age)/.18);
 return {kind,age,pace,height:0,pose:-1}
}
