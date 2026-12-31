// Each exported project embeds this starter in a single self-contained HTML file.
function startProject(kind,title){
 const $=id=>document.getElementById(id);
 const key='astra-v1-'+kind+'-'+title;
 let rows=kind==='stock'?[['Linen shirt',8],['Denim jacket',2],['Canvas tote',14]]:[['Define the brief',0],['Review prototype',0],['Prepare delivery',0]];
 try{rows=JSON.parse(localStorage.getItem(key))||rows}catch{}
 function button(text,fn){const b=document.createElement('button');b.textContent=text;b.onclick=fn;return b}
 function draw(){
 $('list').replaceChildren();
 for(const [i,[name,value]] of rows.entries()){
 const line=document.createElement('div'),n=document.createElement('span');n.textContent=name;line.append(n);
 if(kind==='stock'){
 const qty=document.createElement('b');qty.textContent=value+(value<=3?' · Low':' in stock');if(value<=3)qty.style.color='#b64a21';
 line.append(qty,button('−',()=>{rows[i][1]=Math.max(0,value-1);save()}),button('+',()=>{rows[i][1]=Math.min(999999,value+1);save()}))
 }else line.append(button(value?'✓ Done':'Mark done',()=>{rows[i][1]=1-value;save()}));
 line.append(button('Remove',()=>{rows.splice(i,1);save()}));$('list').append(line)
 }
 $('total').textContent=kind==='stock'?rows.length+' products · '+rows.reduce((a,b)=>a+b[1],0)+' units':rows.filter(r=>r[1]).length+' of '+rows.length+' tasks completed';
 }
 function save(){try{localStorage.setItem(key,JSON.stringify(rows))}catch{$('note').textContent='In-memory session only. Export to keep your data.'}draw()}
 $('form').onsubmit=e=>{e.preventDefault();const v=$('item').value.trim();if(v){rows.push([v,kind==='stock'?Number($('qty').value):0]);$('item').value='';save()}};
 $('csv').onclick=()=>{const content=[kind==='stock'?'Product,Quantity':'Task,Done',...rows.map(([n,v])=>'"'+n.replace(/^(\s*[=+@-])/,"'$1").replaceAll('"','""')+'",'+v)].join('\r\n');
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([content],{type:'text/csv'}));a.download='export.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)};
 draw()
}
