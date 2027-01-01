/* Cross-origin synthetic fixture: does Firefox expose or reject media capture? */
const http = require('node:http');
const path = require('node:path');
const {firefox} = require('playwright');
const wave = Buffer.alloc(44+48000*2);
wave.write('RIFF',0); wave.writeUInt32LE(wave.length-8,4); wave.write('WAVEfmt ',8);
wave.writeUInt32LE(16,16); wave.writeUInt16LE(1,20); wave.writeUInt16LE(1,22);
wave.writeUInt32LE(48000,24); wave.writeUInt32LE(96000,28); wave.writeUInt16LE(2,32); wave.writeUInt16LE(16,34);
wave.write('data',36); wave.writeUInt32LE(96000,40);
for(let i=0;i<48000;i++) wave.writeInt16LE(Math.round(16000*Math.sin(2*Math.PI*440*i/48000)),44+i*2);
const serve = handler => new Promise(resolve => {const s=http.createServer(handler);s.listen(0,'127.0.0.1',()=>resolve(s));});
(async()=>{
 let source,host,browser;
 try {
  source=await serve((req,res)=>{res.writeHead(200,{'Content-Type':'audio/wav','Content-Length':wave.length});res.end(wave);});
  host=await serve((req,res)=>{res.writeHead(200,{'Content-Type':'text/html'});res.end('<button id="start">start</button><button id="resume">resume</button>');});
  browser=await firefox.launch({headless:true});const page=await browser.newPage();
  await page.goto(`http://127.0.0.1:${host.address().port}/`);
  await page.addScriptTag({path:path.join(__dirname,'../firefox-extension/page_meter.js')});
  await page.evaluate(port=>{
   document.querySelector('#start').addEventListener('click',async()=>{
    const audio=new Audio(`http://127.0.0.1:${port}/tone.wav`);audio.loop=true;window.audioFixture=audio;
    await audio.play(); document.body.dataset.ready='yes';
   });
   document.querySelector('#resume').addEventListener('click',()=>soundCloudLevelMeter.read());
  },source.address().port);
  await page.click('#start');await page.waitForFunction(()=>document.body.dataset.ready==='yes');await page.click('#resume');
  await page.waitForTimeout(3000);
  console.log('Cross-origin synthetic media state:',await page.evaluate(()=>soundCloudLevelMeter.status()));
  console.log('Capture probe:',await page.evaluate(()=>{try{const s=window.audioFixture.mozCaptureStream();const n=s.getAudioTracks().length;s.getTracks().forEach(t=>t.stop());return {success:true,tracks:n}}catch(e){return {success:false,name:e.name,message:e.message}}}));
 }finally{if(browser)await browser.close();if(source)source.close();if(host)host.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});