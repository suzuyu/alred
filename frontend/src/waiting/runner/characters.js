// Coordinates share the cat's 56-pixel frame and floor line. The small
// vertical offsets let the back arch on the gather and flatten on extension.
// Each key gives the hip, shoulder, then the two far and two near paws.
const strideKeys=[
 [[-7,-13],[5,-14],[-1,-4],[6,-2],[-3,-2],[2,0]],
 [[-7,-12],[5,-12],[-12,-2],[7,0],[-17,0],[12,-2]],
 [[-7,-8],[5,-9],[-20,-1],[17,0],[-15,0],[13,0]],
 [[-7,-13],[5,-14],[-12,-1],[5,-1],[-14,-3],[0,0]],
 [[-7,-14],[5,-14],[-4,-4],[4,-2],[-6,-4],[0,0]],
 [[-7,-13],[5,-13],[-1,0],[6,-3],[-4,-2],[2,-2]],
 [[-7,-12],[5,-13],[-11,-3],[4,-1],[-15,0],[10,-4]],
 [[-7,-11],[5,-11],[-12,-2],[10,0],[-18,0],[14,-2]]
];
// The rabbit gathers the two hind paws together and leaves the ground
// for two frames. The arc is purely visual and never changes collisions.
const rabbitKeys=[
 [[-7,-13],[5,-14],[-4,-2],[6,-2],[-2,0],[3,0]],
 [[-7,-14],[5,-14],[-13,0],[8,-4],[-10,0],[11,-4]],
 [[-7,-13],[5,-14],[-19,-4],[16,-5],[-16,-3],[13,-4]],
 [[-7,-14],[5,-13],[-14,-4],[15,-3],[-11,-3],[11,-2]],
 [[-7,-14],[5,-12],[-6,-3],[10,0],[-4,-3],[7,0]],
 [[-7,-12],[5,-12],[-4,-1],[7,0],[-1,0],[4,0]],
 [[-7,-13],[5,-14],[-13,0],[8,-3],[-10,0],[11,-3]],
 [[-7,-11],[5,-12],[-17,-1],[14,0],[-14,0],[10,-1]]
];
// Key poses for the loading screen. Feet are expressed relative to the
// floor, so planted paws stay put as the shoulders and hips move.
function gestureKey(kind,t){
 const sin=Math.sin,pi=Math.PI;
 const ease=n=>{n=Math.max(0,Math.min(1,n));return n*n*(3-2*n)};
 const between=(a,b,r)=>Math.round(a+(b-a)*r);
 const envelope=(from,to,ramp)=>ease((t-from)/ramp)*ease((to-t)/ramp);
 const k=envelope(.05,2.35,.42),beat=sin(t*4*pi);
 let hip=[-7,-12],chest=[5,-12],head=[11,-16];
 let feet=[[-5,0],[4,0],[-10,0],[8,0]],tail=0,blink=false,ear=0,otherEar=0;
 let tongue=false,nose=0,lift=null;
 switch(kind){
 case 'stretch':
 case 'bow':{
   const dog=kind==='bow',r=dog?k*(.8+.2*Math.cos(3*pi*(t-.55))):k;
   hip=[between(-7,-10,k),between(-12,-16,r)];
   chest=[5,between(-12,-5,r)];
   head=[between(11,13,r),between(-16,-9,r)];
   feet=[[-6,0],[between(4,12,r),0],[-11,0],[between(8,19,r),0]];
   tail=dog?sin(t*5*pi)*k:(-.8+.17*sin(t*2*pi))*k;blink=!dog&&r>.82;
   break
 }
 case 'wash':
 case 'swat':{
   const wash=kind==='wash';
   hip=[-7,between(-12,-6,k)];chest=[between(5,1,k),between(-12,-15,k)];
   head=[between(11,6,k),between(-16,wash?-17:-22,k)];
   feet=[[-5,0],[4,0],[between(-10,-3,k),0],[7,0]];
   const wave=wash ? .5+.5*beat:Math.max(envelope(.42,1.1,.25),envelope(1.21,1.98,.28));
   if(wash){
     lift=[between(7,10,k),between(-3,-13-6*wave,k)];
     blink=k>.6;tail=.9*k
   }else{
     lift=[between(7,10+10*wave,k),between(-3,-11-12*wave,k)];
     tail=.5*k
   }
   break
 }
 case 'wag':
   hip=[-7,between(-12,-8,k)];chest=[4,between(-12,-14,k)];
   head=[10,between(-16,-21+beat,k)];feet=[[-5,0],[4,0],[-6,0],[8,0]];
   tail=k*sin(t*5*pi);tongue=k>.5;break;
 case 'sniff':
   chest=[6,between(-12,-8,k)];
   head=[between(11,14+sin(t*3*pi),k),between(-16,-8+beat,k)];
   feet=[[-5,0],[7,0],[-10,0],[11,0]];tail=.6*k*sin(t*2*pi);break;
 case 'ears':
   hip=[-7,between(-12,-8,k)];head=[10,between(-16,-19,k)];
   ear=k*(6+5*sin(t*3*pi));otherEar=k*(1+5*Math.cos(t*3*pi));
   nose=Math.round(k*beat);blink=t>1.18&&t<1.32;break;
 case 'look':
   hip=[between(-7,-4,k),between(-12,-10,k)];chest=[between(5,-1,k),between(-12,-21,k)];
   head=[between(11,2+sin(t*2*pi),k),between(-16,-29,k)];
   feet=[[-5,0],[between(4,6,k),between(0,-12,k)],[-1,0],[between(8,3,k),between(0,-11,k)]];
   ear=k*(2+2*beat);otherEar=-2*k;nose=Math.round(k*beat);break
 }
 if(lift)feet[3]=[lift[0],lift[1]+3];
 return {hip,chest,head,feet,tail,ear,otherEar,blink,tongue,nose,lift}
}

const petInk='#17161b',petWhite='#fffefa';
function petFrame(skin,pose,hurt=false,act=null){
 const cat=skin===0||skin===2;
 const rabbit=skin===3;
 const c=document.createElement('canvas');c.width=56;c.height=act?56:44;
 const g=c.getContext('2d');g.translate(28,c.height);
 const ink=petInk,white=petWhite,pink='#ee9b9f';
 const back=cat?'#414043':rabbit?'#f9fafc':'#d9914e',shade=cat?'#383638':rabbit?'#c8cdd9':'#b96b3e';
 const accent=rabbit?'#e1e4eb':'#f3b776';
 const [hip,chest,...feet]=act?[act.hip,act.chest,...act.feet]:(rabbit?rabbitKeys:strideKeys)[pose];
 const body=hip[1],head=act?act.head[1]:chest[1]-3;
 const dx=act?act.head[0]-11:0;
 const wag=act?.tail??0;
 const dot=(x,y,color,w=1,h=1)=>{g.fillStyle=color;g.fillRect(x,y,w,h)};
 // Build a single-pixel contour around each layer, including diagonal joints.
 function layer(paint){
   const cells=new Map();
   const put=(x,y,col)=>cells.set((y+56)*56+x+28,col);
   function brush(x,y,r,col){
    for(let j=-Math.floor(r);j<=r;j++)for(let i=-Math.floor(r);i<=r;i++)
     if(i*i+j*j<=r*r)put(x+i,y+j,col)
   }
   function stroke(a,b,ra,rb,col){
    const n=Math.max(1,Math.abs(b[0]-a[0]),Math.abs(b[1]-a[1]));
    for(let k=0;k<=n;k++){
     const f=k/n,x=Math.round(a[0]+(b[0]-a[0])*f),y=Math.round(a[1]+(b[1]-a[1])*f);
     brush(x,y,ra+(rb-ra)*f,col)
    }
   }
   paint(stroke,brush);
   for(const k of cells.keys()){
    for(const n of [k-1,k+1,k-56,k+56])if(!cells.has(n))dot(n%56-28,Math.floor(n/56)-56,ink)
   }
   for(const [k,col] of cells)dot(k%56-28,Math.floor(k/56)-56,col)
 }
 function paw(i,line,brush){
  const rear=i%2===0,far=i<2,root=rear?hip:chest;
  const [x,y]=feet[i],tip=[x,y-3];
  const joint=[Math.round((x+root[0])/2)+(rear?2:-2),Math.round((root[1]+y-2)/2)];
  const sock=far?'#e3e4e9':white;
  line(root,joint,rear?(rabbit?3.9:3.3):2.5,1.7,far?shade:rear?back:sock);
  line(joint,tip,1.8,1.3,sock);
  brush(x+1,y-3,1.1,sock)
 }
 layer((line,brush)=>{paw(0,line,brush);paw(1,line,brush)});
 if(cat){
  const end=body-7+Math.round(wag*11);
  const bend=wag>0?Math.round(body+wag*3):body-5;
  layer(line=>{
   line(hip,[-15,bend],1.6,1.7,back);
   line([-15,bend],[-18,end],1.7,1.6,skin===2?'#e7862f':back);
   line([-18,end],[-22,end-1],1.6,1.7,white)
  })
 }else if(rabbit){
  layer((line,brush)=>{brush(hip[0]-6,body-3,2.75,accent);brush(hip[0]-7,body-4,2,white)})
 }else{
  const y=body-7+[0,-1,0,1,1,0,-1,0][pose];
  layer(line=>{
   const points=[[-9,body],[-14,y+5],[-18,y+1],[-18,y-2],[-15,y-4],[-11,y-4],[-9,y-2],[-10,y],[-11,y+1]];
   if(act){
    const angle=wag*.7,co=Math.cos(angle),si=Math.sin(angle);
    for(const point of points){
     const x=point[0]+9,y=point[1]-body;
     point[0]=Math.round(-9+x*co-y*si);point[1]=Math.round(body+x*si+y*co)
    }
   }
   for(let i=1;i<points.length;i++)line(points[i-1],points[i],1.45,i===8?1:1.5,i>=6?white:back)
  })
 }
 layer((line,brush)=>{
   // A high, narrow waist leaves daylight between the chest and the paws.
   if(act){
     line(hip,chest,4.1,3.5,back);line(chest,[9+dx,head],3.6,3.8,back);
     if(!rabbit)line([chest[0]+2,chest[1]+2],[9+dx,head+3],1.8,2,white);
     paw(2,line,brush);if(!act.lift)paw(3,line,brush);
     if(skin===2)brush(hip[0],body-1,2.75,'#e7862f');
     return
   }
   line(hip,[0,body],3.95,3.3,back);
   line([0,body],chest,3.2,3.8,back);
   line(chest,[9,head],3.6,3.8,back);
   line([-5,body+2],[5,chest[1]+2],1.25,1.35,white);
   paw(2,line,brush);paw(3,line,brush);
   if(rabbit)brush(-8,body-1,2.3,accent);
   else line([-9,body-2],[-5,body-2],.6,.6,accent)
 });
 if(!rabbit&&!cat){
  const down=act&&head>-13;
  for(let i=0;i<6;i++)dot(down?4+i:3+i+dx,down?chest[1]-3+i:head+1+i,'#be4542',2,1)
 }
 // Keep the Shiba’s muzzle white. Both eyes and the smile centre on column 11.
 const face=cat?[
   '...##.......##....',
   '..#bb#.....#bb#...',
   '..#bwb#...#bwb#...',
   '.#bwwbb###bbww#...',
   '.#bwwwbbbbbbwwb#..',
   '.#bwwwbbbbbbbbb#..',
   '.#bbbbbbbbwwwwwb#.',
   '#bbbbbbbwwwwwwww#.',
   '#bbbbbwwwewwwwwew#',
   '#bbbwwwwwewwwwwew#',
   'bbbwwwwwwewwwwwew#',
   'bbbww##wwwwwwwwww#',
   'bbbbwwwwwwwmmmwww#',
   '.bbbbwwwwwwwwwww#.',
   '...bbwwwwwwwww##..',
   '.....wwwwww###....',
   '.......####.......'
 ]:rabbit?[
   '....#######....',
   '..##wwwwwww##..',
   '.#wwwwwwwwwww#.',
   '.#wwwwwwwwwww#.',
   '#wwwwwwwwwwwww#',
   '#wwwwwwwewwwew#',
   'swwwwwwwewwwew#',
   'swwwwwwwewwwew#',
   'swwppwwwwwnwww#',
   '.swwwwwwwmwmw#.',
   '..swwwwwwwwww#.',
   '...ssswwwww##..',
   '......#####....'
 ]:[
   '...##.......##.....',
   '..#bb#.....#bb#....',
   '..#bwb#...#bwb#....',
   '.#bwwbb###bbww#....',
   '.#bwwbbbbbbbbbb#...',
   '.#bbbbbbbbbbbbbb#..',
   '.#bbbbbbwwwwwwbb#..',
   '#bbbbbbwwwwwwwww#..',
   '#bbbbbwwwewwweww#..',
   '#bbbbwwwwewwweww#..',
   'bbwwwwwwwewwwewww#.',
   'bwwwwwwwwwwwwwwww#.',
   'bwwwwwwwwwwwwwwww#.',
   '.wwwwwwwwmwwwmww#..',
   '..wwwwwwwwmmmww#...',
   '....wwwwwwwwww#....',
   '......########.....'
 ];
 const fx=(rabbit?5:4)+dx,fy=head-(rabbit?7:11);
 if(rabbit){
   const lean=[2,5,10,9,5,2,5,9][pose];
   for(const far of [true,false]){
     const x=(far?15:10)+dx;
     const tilt=act?Math.round(far?act.otherEar-1:act.ear+4):far?lean-1:lean+4;
     const tip=[x-tilt,fy-9+(far?0:2)+Math.floor((act?Math.abs(tilt):lean)/3)];
     layer(line=>{
       line([x,fy+2],tip,1.25,1.8,far?accent:white);
       line([x,fy],tip,.45,.6,pink)
     })
   }
 }
 const palette={'#':ink,w:white,b:back,s:accent,p:pink,e:hurt||act?.blink?white:ink,m:hurt?white:ink,n:'#d67984'};
 face.forEach((row,y)=>[...row].forEach((v,x)=>{if(palette[v])dot(fx+x,fy+y,palette[v])}));
 if(act?.blink){
   const y=head-1;
   dot(fx+8,y,ink,3);dot(fx+(rabbit?12:14),y,ink,2)
 }
 if(act?.tongue){dot(fx+10,fy+14,ink,3,3);dot(fx+11,fy+14,pink,1,2)}
 if(act?.nose){dot(fx+10,fy+8,white);dot(fx+10,fy+8+act.nose,'#d67984')}
 if(act?.lift){
   layer((line,brush)=>{
     const elbow=[chest[0]+4,chest[1]+4];
     line(chest,elbow,1.7,1.7,white);line(elbow,act.lift,1.6,1.6,white);
     brush(...act.lift,act.lift[1]<=-4?2:1.5,white)
   })
 }
 if(hurt){
   for(let i=0;i<3;i++){
    const shift=i===1?1:0;
    dot((rabbit?12:13)+shift,head-2+i,ink);dot(17-shift,head-2+i,ink)
   }
   dot(14,head+3,ink,3,2);dot(15,head+4,pink)
 }
 return {c,feet,body,head}
}

function catFrame(sprite,skin,i){
  const c=document.createElement('canvas');c.width=438;c.height=439;const g=c.getContext('2d');
  g.drawImage(sprite,-438*i,0);
  const im=g.getImageData(0,0,438,439),a=im.data,stack=[0];
  while(stack.length){
   const k=stack.pop(),j=k*4;
   if(!a[j+3]||a[j]<190||a[j+1]<190||a[j+2]<190)continue;
   a[j+3]=0;
   if(k%438)stack.push(k-1);if(k%438<437)stack.push(k+1);
   stack.push(k-438,k+438);
  }
  let bottom=438;while(bottom&&!a.subarray(bottom*438*4,(bottom+1)*438*4).some((v,k)=>k%4===3&&v))bottom--;
  if(skin===2){
   for(let k=0;k<a.length;k+=4){
    if(!a[k+3])continue;
    const u=k/4%438,v=Math.floor(k/4/438);
    if(a[k]>34 && a[k]<150 && Math.cos((u+v*.4)/43)>-.4){a[k]=231;a[k+1]=134;a[k+2]=47}
   }
  }
  g.putImageData(im,0,0);
  return {c,bottom}
}

// Front-facing miniatures for the two score tables, independent of sprite loading.
const characterNames=['ハチワレ','柴犬','三毛猫','白ウサギ'];
function rankingFace(skin){
 if(!Number.isInteger(skin)||!characterNames[skin])return null;
 const icon=document.createElement('canvas');
 icon.width=18;icon.height=18;icon.className='rankFace';
 icon.setAttribute('role','img');icon.setAttribute('aria-label',characterNames[skin]);icon.title=characterNames[skin];
 const g=icon.getContext('2d');
 const fur=['#353749','#ed9745','#393341','#fffdfa'][skin];
 const colors={x:'#18172a',f:fur,w:'#fffdf4',o:'#ed8a37',p:'#f598a1',s:'#c4cedf',b:'#ad5b2c'};
 const rows=skin===3?[
  '....xxx....xxx....','...xwwwx..xwwwx...','...xwpwx..xwpwx...',
  '...xwpwx..xwpwx...','...xwpwx..xwpwx...','...xwwwxxxxwwwx...',
  '...xwwwwwwwwwwx...','..xwwwwwwwwwwwwx..','..xwwwwwwwwwwwwx..',
  '.xwwwwwwwwwwwwwwx.','.xwwwxxwwwwxxwwwx.','.xwwwxxwppwxxwwwx.',
  '.xwppwwwxxwwwppwx.','..xwwwwxwwxwwwwx..','...xswwwwwwwwsx...',
  '....xxssssssxx....','......xxxxxx......'
 ]:skin===1?[
  '..................','...xx........xx...','..xffx......xffx..',
  '..xfpfx....xfpfx..','..xfppfxxxxfppfx..','..xffbffffffbffx..',
  '..xffffffffffffx..','.xfffwwffffwwfffx.','.xffffffffffffffx.',
  '.xfffxxffffxxfffx.','xffwwxxffffxxwwffx','xfwwwwwwwwwwwwwwfx',
  'xwwwwwwwxxwwwwwwwx','.xwwwwwxwwxwwwwwx.','..xwwwwwwwwwwwwx..',
  '...xxssssssssxx...','.....xxxxxxxx.....'
 ]:[
  '..................','..xx..........xx..','..xfx........xfx..',
  '..xfpx......xpfx..','..xfpfx....xfpfx..','..xffffxxxxffffx..',
  '..xfffffwwfffffx..','.xffffffwwffffffx.','.xfffffwwwwfffffx.',
  '.xffwxxwwwwxxwffx.','xfwwwxxwwwwxxwwwfx','xwwwwwwwwwwwwwwwwx',
  'xwwppwwwxxwwwppwwx','.xwwwwwxwwxwwwwwx.','..xwwwwwwwwwwwwx..',
  '...xxssssssssxx...','.....xxxxxxxx.....'
 ];
 rows.forEach((row,y)=>[...row].forEach((pixel,x)=>{
   const c=colors[skin===2&&pixel==='f'&&x<9?'o':pixel];
   if(c){g.fillStyle=c;g.fillRect(x,y,1,1)}
 }));
 return icon
}
export { catFrame, petFrame, characterNames, rankingFace, gestureKey };
