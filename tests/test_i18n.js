'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../static/i18n.js'),'utf8');
const messages=JSON.parse(source.match(/const messages=([\s\S]*?);\n const key=/)[1]);
function load({url='https://example.test/',saved,languages=['zh-CN'],blocked=false}={}){
 const storage=new Map(saved?[['agentrecharge-language',saved]]:[]);
 const doc={documentElement:{},querySelectorAll:()=>[],getElementById:()=>null};
 const sandbox={URL,Map,document:doc,location:{href:url},navigator:{languages},history:{replaceState(){}},localStorage:{getItem:k=>{if(blocked)throw Error();return storage.get(k);},setItem:(k,v)=>{if(blocked)throw Error();storage.set(k,v);}}};
 sandbox.window=sandbox;vm.runInNewContext(source,sandbox);return {api:sandbox.I18N,doc,storage};
}
assert.equal(load({languages:['en-US','ru-RU']}).api.language,'en');
assert.equal(load({languages:['en-GB']}).api.language,'en');
assert.equal(load({saved:'en',languages:['zh-CN']}).api.language,'en');
assert.equal(load({saved:'fa',languages:['ru']}).api.language,'fa');
assert.equal(load({url:'https://example.test/?lang=be',saved:'fa'}).api.language,'be');
assert.equal(load({url:'https://example.test/?lang=invalid',languages:['ja']}).api.language,'zh-CN');
assert.equal(load({blocked:true,languages:['fa-IR']}).api.language,'fa');
for(const lang of ['zh-CN','ru','be','fa','en']){
 const {api,doc,storage}=load({saved:lang});
 assert.equal(doc.documentElement.dir,lang==='fa'?'rtl':'ltr');
 for(const [key,values] of Object.entries(messages)){
  assert.equal(values.length,4,key);assert.ok(values.every(v=>typeof v==='string'&&v.length),key);
  if(lang!=='zh-CN')assert.ok(!/[\u3400-\u9fff]/.test(api.t(key)),key);
 }
 // Interpolated customer content is never translated or reinterpreted.
 const values=['验证卡密','<img src=x onerror=alert(1)>','AR-SYNTHETIC-123','friend@example.test'];
 for(const value of values){assert.ok(api.html(['<p>验证卡密</p><span>','</span>'],value).endsWith('<span>'+value+'</span>'));}
 api.setLanguage('ru');assert.equal(storage.get('agentrecharge-language'),'ru');
 api.setLanguage('unknown');assert.equal(api.language,'ru');
 assert.equal(api.digits('۱۲۳٫۴۵'),'123.45');assert.equal(api.digits('١٢٣,٤٥'),'123.45');
 assert.equal(api.t('AR-SYNTHETIC-123'),'AR-SYNTHETIC-123');
}
console.log(`i18n checks passed: ${Object.keys(messages).length} messages, locale detection/persistence, RTL, digits and unchanged interpolated customer data.`);
