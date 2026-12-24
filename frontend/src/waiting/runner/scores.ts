// Stable ties favour older runs. Only the new run gets a rename handle.
// Earlier saves without an entry ID are still valid and remain read-only.
type ScoreRow={skin?:number;course?:number;nearMisses?:number;player:string;score:number;won:boolean;seconds:number};
type ScoreStorage={getItem:(key:string)=>string|null;setItem:(key:string,value:string)=>void};
function validRow(value:unknown):value is ScoreRow{
 if(!value||typeof value!=='object')return false;
 const row=value as ScoreRow;
 return typeof row.player==='string'&&typeof row.won==='boolean'&&
   Number.isSafeInteger(row.score)&&row.score>=0&&Number.isFinite(row.seconds)&&row.seconds>=0
}
function scoreOrder(a:ScoreRow,b:ScoreRow){
 return b.score-a.score||Number(b.won)-Number(a.won)||a.seconds-b.seconds
}
type StoredScore=ScoreRow & {entryId?:string};
function publicRow({entryId,...row}:StoredScore){return row}
export function entryName(name:string){
 return Array.from(name.trim()).slice(0,12).join('').trim()
}
export function createScoreboard(key:string|null,store?:ScoreStorage){
 let entries:StoredScore[]=[],persistent=!!key;
 function load(){
   if(key&&persistent){
     try{
       const raw=JSON.parse((store??localStorage).getItem(key)??'[]');
       entries=Array.isArray(raw)?raw.filter(validRow).sort(scoreOrder).slice(0,10):[]
     }catch{persistent=false}
   }
   return entries.slice()
 }
 function write(all:StoredScore[]){
   entries=all.slice(0,10);
   if(key&&persistent){
     try{(store??localStorage).setItem(key,JSON.stringify(entries))}
     catch{persistent=false}
   }
 }
 function submit(result:ScoreRow){
   const row:StoredScore={...result,player:result.player.trim().slice(0,48)||'Player 1'};
   const all=load();
   const newRecord=row.score>(all[0]?.score??0);
   all.push(row);all.sort(scoreOrder);
   const rank=all.indexOf(row)+1;
   const view=(rank:number)=>({rank,newRecord:newRecord&&rank===1,top:entries.slice(0,5).map(publicRow),persistent});
   if(rank>5){
     if(rank<=10)write(all);
     return view(rank)
   }
   const id=Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
   row.entryId=id;
   write(all);
   function rename(input:string){
     // A different tab may have changed the order since the result appeared.
     const current=load(),index=current.findIndex(entry=>entry.entryId===id);
     const player=entryName(input);
     const updated=index>=0&&index<5&&!!player;
     if(updated){
       current[index]={...current[index],player};
       write(current)
     }
     return {...view(index<0?11:index+1),updated}
   }
   return {...view(rank),rename}
 }
 return {read:()=>load().map(publicRow),submit}
}
