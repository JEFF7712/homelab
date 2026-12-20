// Hand-drawn bitmap alphabet. Each row is a five-bit mask.
const letters={
  g:[15,27,27,27,15,3,30],o:[14,27,27,27,14],
  p:[30,27,27,27,30,24,24],s:[15,24,14,3,30],
  e:[14,27,31,24,15],r:[23,28,24,24,24],v:[27,27,27,10,4]
};
const logo=document.getElementById('logo').getContext('2d');
[...'goops server'].forEach((ch,i)=>{
  (letters[ch]||[]).forEach((row,y)=>{
    logo.fillStyle=i<5?'#fff3c5':'#baf37f';
    for(let x=0;x<5;x++)if(row&(16>>x))logo.fillRect(i*6+x+1,y,1,1);
  });
});
function landscape(){
  const canvas=document.getElementById('sky'), c=canvas.getContext('2d');
  const h=canvas.height=240,w=canvas.width=Math.round(240*innerWidth/innerHeight);
  let seed=32;
  function rnd(){seed=seed*16807%2147483647;return seed/2147483647}
  function box(x,y,width,height,color){
    c.fillStyle=color;c.fillRect(Math.floor(x),Math.floor(y),Math.ceil(width),Math.ceil(height));
  }
  const sky=c.createLinearGradient(0,0,0,165);
  ['#24244e','#59437c','#c96a91','#ff9972','#ffcf89'].forEach((s,i)=>sky.addColorStop(i/4,s));
  box(0,0,w,h,sky);
  for(let i=0;i<w/3;i++){
    const x=rnd()*w,y=rnd()*85;
    box(x,y,1,1,'#ffebbeaa');
    if(i%14===0){box(x-1,y,3,1,'#fee6bf');box(x,y-1,1,3,'#fee6bf')}
  }
  const sun=w*.79;
  for(let i=4;i>=0;i--)box(sun-12-4*i,90-4*i,24+8*i,24+8*i,i?'#ffd48520':'#fff1aa');
  for(let i=0;i<w/17;i++){
    const x=rnd()*w,y=60+rnd()*65,n=4+rnd()*32;
    box(x,y,n,2,'#ffa28899');box(x+3,y-2,n*.6,2,'#ffae8c99');box(x-4,y+2,n+4,1,'#ffd3a488');
  }
  function pine(x,y,s,dark,light){
    box(x-s,y-8*s,2*s,8*s,dark);
    for(let j=0;j<8;j++){
      const a=[1,2,3,2,4,3,5,4][j];
      box(x-a*s,y+(j-10)*s,2*a*s,s,dark);
      box(x-a*s,y+(j-10)*s,s*2,s,light);
    }
  }
  for(let j=0;j<3;j++){
    let r=0;
    for(let x=0;x<w;x+=2){
      r=.87*r+6*rnd()-3;
      const y=134+j*14+13*Math.sin(x/19+j*2)+6*Math.sin(x/8)+r-25*Math.abs(2*x/w-1);
      const ink=['#935579','#65466e','#373856'][j];
      box(x,y,2,180-y,ink);
      if(j===2&&rnd()<.55)pine(x,y+1,.35+rnd()*.8,ink,ink);
    }
  }
  const lake=c.createLinearGradient(0,161,0,h);
  lake.addColorStop(0,'#de8390');lake.addColorStop(.32,'#735e90');lake.addColorStop(1,'#223555');
  box(0,161,w,80,lake);
  for(let i=0;i<2*w;i++){
    const x=rnd()*w,y=161+rnd()*80;
    box(x,y,2+8*rnd(),1,Math.abs(x-sun)<rnd()*22?'#ffc087':'#ffb2ab44');
  }
  // Two forested banks, with stepped grass caps and dark stone below.
  for(let side=0;side<2;side++){
    c.save();
    if(side){c.translate(w,0);c.scale(-1,1)}
    for(let x=0;x<w*.27;x+=4){
      const y=142+Math.floor(x/w*29)*4+side*7;
      box(x,y,4,182+side*8-y,'#192d40');
      box(x,y,4,3,'#447467');
      if(x<w*.17&&rnd()<.64)pine(x,y,1+3*rnd(),'#183043','#28505a');
    }
    for(let x=0;x<w*.33;x+=5){
      const y=192+Math.floor(x/w*25)*6+side*7;
      box(x,y,5,70,'#101e30');box(x,y,5,4,'#255051');
      if(rnd()<.7)box(x+1,y-2,1,2,'#76aa68');
      if(x<w*.1)pine(x,y,4+6*rnd(),'#102234','#1a3a43');
    }
    c.restore();
  }
  // Lantern-lit cabin on the left bank.
  const x=Math.floor(w*.15),y=159;
  box(x-15,y+7,33,11,'#172b3b');box(x-15,y+6,33,2,'#8bb469');
  box(x-11,y-6,24,12,'#783e39');
  for(let j=0;j<6;j++)box(x-11,y-6+j*2,24,1,'#ac6444');
  box(x-5,y-18,4,8,'#472a3e');
  for(let j=0;j<5;j++)box(x-4+j*2,y-21-j*3,3+j,2,'#ffe0bd77');
  for(let j=0;j<6;j++){
    box(x-4-j*2,y-16+j*2,10+j*4,2,'#382a40');
    box(x-4-j*2,y-16+j*2,2,2,'#ff9861');
  }
  box(x-1,y-3,4,9,'#452c36');
  for(const dx of [-9,6]){
    box(x+dx,y-2,5,5,'#ffb448');box(x+dx+2,y-2,1,5,'#a65836');
    box(x+dx,y,5,1,'#a65836');box(x+dx-2,y-4,9,9,'#ffad3822');
  }
  for(let i=0;i<w/6;i++){
    const x=rnd()*w,y=158+82*rnd();
    box(x-1,y-1,3,3,'#f9d75c20');box(x,y,1,1,'#ffdf73');
  }
}
landscape();
window.addEventListener('resize',landscape);
