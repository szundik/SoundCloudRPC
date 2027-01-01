const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const source = fs.readFileSync(require('node:path').join(__dirname, '../firefox-extension/meter_client.js'), 'utf8');
test('client accepts only bounded same-page meter messages', () => {
  let listener; const window = {location:{origin:'https://soundcloud.com'},addEventListener:(type,fn)=>{if(type==='message') listener=fn;}};
  const sandbox={window,Array,Number,Date,Set}; vm.createContext(sandbox); vm.runInContext(source,sandbox);
  const send=(data,origin=window.location.origin,src=window)=>listener({data,origin,source:src});
  send({type:'soundcloud-rpc-meter-v1',state:'active',levels:Array(12).fill(0.5)});
  assert.equal(vm.runInContext('soundCloudLevelMeter.read()',sandbox).length,12);
  send({type:'soundcloud-rpc-meter-v1',state:'active',levels:Array(12).fill(9)});
  assert.equal(vm.runInContext('soundCloudLevelMeter.read()[0]',sandbox),0.5);
  send({type:'soundcloud-rpc-meter-v1',state:'active',levels:Array(12).fill(0.2)},'https://elsewhere.test');
  assert.equal(vm.runInContext('soundCloudLevelMeter.read()[0]',sandbox),0.5);
  send({type:'soundcloud-rpc-meter-v1',state:'no_audio_element',levels:null});
  assert.equal(vm.runInContext('soundCloudLevelMeter.status()',sandbox),'no_audio_element');
  assert.equal(vm.runInContext('soundCloudLevelMeter.read()',sandbox),null);
});