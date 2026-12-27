// A point is one current entry. Lines encode group membership only.
function orbitMap(host, onSelect, onScale) {
  const canvas = document.createElement('canvas');
  const tip = document.createElement('div');
  const ctx = canvas.getContext('2d');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const tau = Math.PI * 2;
  canvas.setAttribute('aria-hidden','true');
  tip.className='mapTip';
  tip.hidden=true;
  host.replaceChildren(canvas,tip);
  let groups=[], width=0, height=0, dpr=1, scale=1, tx=0, ty=0, drag=null;
  let hubs=[], points=[], total=0, hover=null, stars=[], frame=0, phase=0;
  const rgb=(c,a)=>c+Math.round(Math.min(a,1)*255).toString(16).padStart(2,'0');
  function disc(x,y,r,c,fill=true,lw=1,start=0,end=tau) {
    ctx.beginPath();
    ctx.arc(x,y,r,start,end);
    if (fill) {ctx.fillStyle=c;ctx.fill();}
    else {ctx.strokeStyle=c;ctx.lineWidth=lw;ctx.stroke();}
  }
  function halo(x,y,r,c,a) {
    const glow=ctx.createRadialGradient(x,y,0,x,y,r);
    glow.addColorStop(0,rgb(c,a));
    glow.addColorStop(.52,rgb(c,a*.3));
    glow.addColorStop(1,rgb(c,0));
    ctx.fillStyle=glow;ctx.fillRect(x-r,y-r,2*r,2*r);
  }
  function rng(seed) {
    let n=seed;
    return ()=>{n=(Math.imul(1664525,n)+1013904223)>>>0;return n/4294967296;};
  }
  function fitLabel(text,max) {
    let s=Array.from(text).slice(0,32);
    while (s.length>1 && ctx.measureText(s.join('')).width>max-8) s.pop();
    return s.join('')+(s.length<Array.from(text).length?'…':'');
  }
  function layout() {
    const rand=rng(381);
    total=groups.reduce((s,g)=>s+g.items.length,0);
    hubs=[];points=[];hover=null;tip.hidden=true;
    stars=Array.from({length:Math.min(540,Math.floor(width*height/740))},()=>[rand()*width,rand()*height,.25+rand()*.77,rand()*.49+.1]);
    const n=groups.length;
    const crowded=n>8 || width<490 || height<350;
    const w=width*(width<480?.342:.366),h=(height-30)*.37;
    groups.forEach((group,i)=>{
      const angle=(i/n)*tau-Math.PI/2+(n%2 ? .07 : Math.PI/n);
      const rx=w*(i%2 ? .96:1),ry=h*(i%3===0?.93:1);
      const x=rx*Math.cos(angle),y=ry*Math.sin(angle)-8;
      const radius=(crowded?10.5:14)+Math.min(7,Math.log2(group.items.length+1)*1.1);
      const cap=Math.max(28,Math.min(width*.114,height*.154,Math.sqrt(width*height/Math.max(n,1))*.41));
      const node={x,y,r:radius,group,color:group.color,angle,i,crowded};
      hubs.push(node);
      group.items.forEach((entry,k)=>{
        const a=k*2.39996323+angle*4;
        const dist=radius+7+Math.sqrt((k+.65)/group.items.length)*Math.max(12,cap-radius-3);
        const dx=dist*Math.cos(a), dy=dist*Math.sin(a)*.86;
        const bias=(dy>radius && dy<radius+24 && Math.abs(dx)<46) ? (dx<0?-1:1)*25:0;
        const pt={x:x+dx+bias,y:y+dy,entry,group,r:1.4+rand()*1.25,i};
        if (Math.abs(pt.x)>width/2-5) pt.x=x-dx;
        if (Math.abs(pt.y)>height/2-5) pt.y=y-dy;
        points.push(pt);
      });
    });
    draw();
  }
  function core(r) {
    halo(0,0,r*2.3,'#308cff',.24);halo(0,0,r*1.55,'#3ad9ff',.16);
    disc(0,0,r*1.31,'#4ac6f845',false);
    ctx.setLineDash([1,5]);disc(0,0,r*1.2,'#65deff9b',false,1.4);ctx.setLineDash([]);
    for(let i=0;i<64;i++){
      const a=tau*i/64+phase;
      disc(0,0,r*1.08,i%4===0?'#8dfbff':'#479dcb',false,i%4===0?3.3:1.5,a,a+.031);
    }
    const glass=ctx.createRadialGradient(0,-r*.65,1,0,0,r);
    glass.addColorStop(0,'#1b5a76');glass.addColorStop(.6,'#123451');glass.addColorStop(1,'#112f54');
    disc(0,0,r*.94,glass);
    disc(0,0,r*.94,'#66dff2bb',false,1.2);
    disc(0,0,r*.95,'#aeffff',false,2,phase*2,phase*2+.96);
    disc(0,0,r*1.31,'#61cdee',false,1.4,2.1-phase,3.7-phase);
    disc(0,0,r*1.31,'#a0fafa',false,1.4,4.8-phase,5.35-phase);
    for (let i=0;i<3;i++) {
      const a=phase*.9+tau*i/3;
      const x=r*1.31*Math.cos(a),y=r*1.31*Math.sin(a);
      halo(x,y,8,'#62ecff',.9);disc(x,y,1.9,'#c8ffff');
    }
    ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillStyle='#ecffff';
    ctx.font='600 '+(total>9999?r*.44:r*.60)+'px "Segoe UI",sans-serif';
    ctx.fillText(total.toLocaleString('en'),0,-r*.16);
    ctx.font='500 '+Math.max(10,r*.25)+'px "Microsoft YaHei UI",sans-serif';ctx.fillStyle='#a8ecfa';
    ctx.fillText('记忆条目',0,r*.39);
  }
  function draw() {
    if(!width || !height) return;
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,width,height);
    for (const [x,y,r,a] of stars) disc(x,y,r,rgb('#adcaff',a));
    ctx.save();
    ctx.translate(width/2+tx,height/2+ty);ctx.scale(scale,scale);
    const dim=Math.min(width,height);
    for (let i=0;i<4;i++) {
      ctx.strokeStyle=i%2?'#689bbc26':'#608fb322';ctx.lineWidth=.8;
      ctx.setLineDash(i%2?[2,6]:[]);
      ctx.beginPath();ctx.ellipse(0,0,width*(.235+i*.058),height*(.24+i*.061),-.16+.1*i,0,tau);ctx.stroke();
    }
    ctx.setLineDash([]);
    const active=hover?.group;
    for (const h of hubs) {
      const s=active===h.group?1:.62;
      const grad=ctx.createLinearGradient(0,0,h.x,h.y);
      grad.addColorStop(0,rgb('#5ccfff',.1));grad.addColorStop(.34,rgb(h.color,.52*s));grad.addColorStop(1,rgb(h.color,.95*s));
      ctx.beginPath();ctx.moveTo(0,0);ctx.quadraticCurveTo(h.x*.5-h.y*.14,h.y*.5+h.x*.14,h.x,h.y);
      ctx.strokeStyle=grad;ctx.lineWidth=active===h.group?1.9:1.1;ctx.stroke();
      const u=reduce.matches?.68:(phase*.45+h.i*.203)%1;
      const x=u*h.x-u*(1-u)*h.y*.28,y=u*h.y+u*(1-u)*h.x*.28;
      halo(x,y,6,h.color,.8);disc(x,y,1.5,'#e0fbff');
      halo(h.x,h.y,h.r*4.6,h.color,.18);
    }
    for(const p of points) {
      const h=hubs[p.i], lit=hover===p;
      const alpha=active && active!==p.group ? .35 : 1;
      if (h.group.items.length<130 || lit) {
        ctx.strokeStyle=rgb(h.color,lit?.85:.15*alpha);ctx.lineWidth=lit?1.4:.6;ctx.beginPath();ctx.moveTo(h.x,h.y);ctx.lineTo(p.x,p.y);ctx.stroke();
      }
      if (lit || p.r>2.1) halo(p.x,p.y,lit?14:7,h.color,lit?.86:.39*alpha);
      disc(p.x,p.y,lit?4:p.r,lit?'white':rgb(h.color,alpha*.92));
    }
    for (const h of hubs) {
      const {x,y,r,color,group}=h;
      const lit=active===group;
      halo(x,y,r*1.9,color,lit?.74:.37);
      disc(x,y,r+5,rgb(color,lit?.84:.35),false,.85);
      const orb=ctx.createRadialGradient(x-r*.35,y-r*.42,.5,x,y,r);
      orb.addColorStop(0,rgb(color,.85));orb.addColorStop(.14,rgb(color,.54));orb.addColorStop(1,'#0b1e35');
      disc(x,y,r,'#091527');disc(x,y,r,orb);disc(x,y,r,color,false,lit?2:1.3);
      ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillStyle='#f8feff';
      ctx.font='600 '+(r*.88)+'px "Segoe UI",sans-serif';ctx.fillText(group.items.length.toLocaleString('en'),x,y-.4,r*1.55);
      ctx.font='550 '+(h.crowded?11.5:13)+'px "Segoe UI","Microsoft YaHei UI",sans-serif';
      const label=fitLabel(group.name,Math.min(width*.25,128));
      const labelWidth=ctx.measureText(label).width+14;
      const ly=y+r+18;
      h.box={x:x-labelWidth/2,y:ly-10,w:labelWidth};
      ctx.fillStyle='#0a1629e0';ctx.beginPath();ctx.roundRect(h.box.x,h.box.y,labelWidth,21,6);ctx.fill();
      ctx.fillStyle=lit?color:'#dfecff';ctx.fillText(label,x,ly);
    }
    core(Math.max(26,Math.min(45,dim*.109)));
    ctx.restore();
  }
  function hit(x,y) {
    x=(x-width/2-tx)/scale;y=(y-height/2-ty)/scale;
    if (Math.hypot(x,y)<Math.max(26,Math.min(45,Math.min(width,height)*.109))) return {core:true};
    const h=hubs.find(h=>Math.hypot(x-h.x,y-h.y)<=h.r+4 || (h.box && x>=h.box.x && x<=h.box.x+h.box.w && y>=h.box.y && y<h.box.y+21));
    if (h) return h;
    let best=null, dist=Math.max(4,8/scale);
    for (const p of points) {
      const d=Math.hypot(x-p.x,y-p.y);
      if (d<dist) {dist=d;best=p;}
    }
    return best;
  }
  function move(x,y) {
    tx=Math.max(-width*scale*.48,Math.min(width*scale*.48,x));
    ty=Math.max(-height*scale*.48,Math.min(height*scale*.48,y));
    tip.hidden=true;hover=null;draw();
  }
  function zoom(factor,x=width/2,y=height/2) {
    const next=Math.min(4,Math.max(.65,scale*factor)),ratio=next/scale;
    scale=next;move(tx*ratio+(x-width/2)*(1-ratio),ty*ratio+(y-height/2)*(1-ratio));onScale(Math.round(scale*100));
  }
  function reset() {scale=1;move(0,0);onScale(100);}
  const observer=new ResizeObserver(()=>{
    width=host.clientWidth;height=host.clientHeight;dpr=Math.min(devicePixelRatio||1,2);
    if(!width||!height)return;
    canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);layout();
  });
  observer.observe(host);
  canvas.addEventListener('wheel',e=>{e.preventDefault();zoom(e.deltaY>0?1/1.13:1.13,e.offsetX,e.offsetY);},{passive:false});
  canvas.onpointerdown=e=>{
    if(e.button!==0)return;
    canvas.setPointerCapture(e.pointerId);drag={x:e.offsetX,y:e.offsetY,tx,ty,moved:false};
  };
  canvas.onpointermove=e=>{
    const {offsetX:x,offsetY:y}=e;
    if(drag) {
      if(Math.hypot(x-drag.x,y-drag.y)>4)drag.moved=true;
      if(drag.moved){canvas.style.cursor='grabbing';move(drag.tx+x-drag.x,drag.ty+y-drag.y);}
      return;
    }
    const item=hit(x,y);
    if(item!==hover){hover=item;draw();}
    canvas.style.cursor=item?'pointer':'grab';
    tip.hidden=!item;
    if(item) {
      tip.textContent=item.core?'浏览全部记忆':item.entry?item.entry.title:item.group.name+' · '+item.group.items.length+' 条记忆';
      tip.style.left=Math.max(4,Math.min(width-tip.offsetWidth-6,x+12))+'px';
      tip.style.top=Math.max(4,Math.min(height-tip.offsetHeight-6,y+14))+'px';
    }
  };
  canvas.onpointerup=e=>{
    const click=drag&&!drag.moved;
    drag=null;canvas.style.cursor='grab';tip.hidden=true;
    if(click) {const item=hit(e.offsetX,e.offsetY);if(item)onSelect(item);}
  };
  canvas.onpointercancel=()=>{drag=null;};
  canvas.onpointerleave=()=>{hover=null;tip.hidden=true;draw();};
  function tick(ms) {
    if(!reduce.matches && width>0 && height>0 && !document.hidden && !document.querySelector('dialog[open]') && ms-frame>80) {
      phase=ms*.00013;frame=ms;draw();
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
  return {set(data){groups=data;reset();layout();},reset,zoom};
}
