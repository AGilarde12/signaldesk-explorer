/* Execute the actual page JavaScript with DOM stubs. This is NOT browser/layout QA. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync('site/index.html','utf8').match(/<script>([\s\S]*?)<\/script>/)[1];
const data=JSON.parse(fs.readFileSync(fs.existsSync('site/scores.json')?'site/scores.json':'site/scores_list.json','utf8'));
const files={'scores_list.json':JSON.parse(fs.readFileSync('site/scores_list.json','utf8')),'scores_detail.json':JSON.parse(fs.readFileSync('site/scores_detail.json','utf8'))};
const nodes=new Map();let blobs=[];
function node(key){if(!nodes.has(key))nodes.set(key,{innerHTML:'',textContent:'',value:'',hidden:false,dataset:{},style:{},classList:{add(){},remove(){},toggle(){}},setAttribute(){},removeAttribute(){},addEventListener(){},focus(){},scrollIntoView(){},click(){this.onclick?.({target:this})},querySelectorAll(){return []}});return nodes.get(key)}
const sandbox={console,Blob,URL:class extends URL{static createObjectURL(b){blobs.push(b);return 'blob:test'}},URLSearchParams,
 document:{querySelector:node,querySelectorAll:()=>[],createElement:()=>node('download'),addEventListener(){},body:node('body')},
 window:{addEventListener(){}},history:{replaceState(){}},location:{search:'',hash:''},setTimeout,clearTimeout,
 fetch:async u=>({ok:true,json:async()=>files[u]||data}),requestAnimationFrame:f=>f()};
vm.createContext(sandbox);vm.runInContext(source,sandbox);
const run=s=>vm.runInContext(s,sandbox);const checks=[];function check(name,condition){checks.push({name,pass:Boolean(condition)})}
(async()=>{await new Promise(r=>setTimeout(r,20));await run('DETAIL');check('data loaded',run('D.rows.length')===data.rows.length);
 check('default suppresses listed and account-team customers',run('rows().every(r=>!isCust(r))'));
 const states=[];
 for(const state of ["mode='score';lane='';kind='all';cust=false", "mode='product';cust=true", "mode='score';lane='white_glove';cust=false", "lane='partnerships'", "lane='am';cust=true", "lane='';kind='person';cust=false"]){
  run(state);const count=run('rows().length');await run('csv()');const csv=await blobs.at(-1).text();
  // CSV records can contain newlines inside a quoted field; count via a small state machine.
  let quoted=false,n=0;for(let i=0;i<csv.length;i++){if(csv[i]==='"'){if(quoted&&csv[i+1]==='"'){i++;continue}quoted=!quoted}else if(csv[i]==='\n'&&!quoted)n++}
  check('CSV count equals filtered rows: '+state,n===count);
  check('CSV contains no monetary figures: '+state,!/(?:\$|USD|€|£)\s*\d|\b\d+(?:\.\d+)?\s*(?:million|billion)\s+(?:in\s+)?(?:revenue|funding|valuation)/i.test(csv));
  if(state.includes("mode='product'"))check('product mode never includes listed customers',run('rows().every(r=>!r.listed_customer)'));
  states.push({state,count});
 }
 const panels=[];
 for(const lane of ['sdr_ai_native','partnerships','am']){
  const r=data.rows.find(r=>r.lane===lane);run(`show(${JSON.stringify(r.id)})`);
  const html=node('#body').innerHTML||node('#db').innerHTML||[...nodes.values()].map(n=>n.innerHTML).join('');
  panels.push({lane,id:r.id,generated:true});check('panel generated '+lane,html.includes('Summary'));
 }
 fs.mkdirSync('data/review',{recursive:true});fs.writeFileSync('data/review/page_vm.json',JSON.stringify({kind:'JavaScript execution with DOM stubs; no layout, pixels or focus validation',checks,states,panels,header:node('#lede').innerHTML},null,2));
 console.log(JSON.stringify({passed:checks.filter(x=>x.pass).length,failed:checks.filter(x=>!x.pass),states}));
})().catch(e=>{console.error(e);process.exitCode=1});
