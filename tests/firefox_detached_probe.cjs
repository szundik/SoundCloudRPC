/* Synthetic Firefox-only test; CI uses a virtual silent audio sink. */
const assert = require('node:assert/strict');
const path = require('node:path');
const {firefox} = require('playwright');
(async () => {
  const browser = await firefox.launch({headless:true});
  try {
    const page = await browser.newPage();
    await page.setContent('<button id="start">start</button><button id="resume">resume</button>');
    await page.addScriptTag({path:path.join(__dirname,'detached_media_probe.js')});
    await page.evaluate(() => {
      document.querySelector('#start').addEventListener('click', async () => {
        const rate=48000, count=rate, data=new ArrayBuffer(44+count*2), view=new DataView(data);
        const text=(offset,value)=>[...value].forEach((ch,i)=>view.setUint8(offset+i,ch.charCodeAt(0)));
        text(0,'RIFF'); view.setUint32(4,36+count*2,true); text(8,'WAVE'); text(12,'fmt '); view.setUint32(16,16,true);
        view.setUint16(20,1,true); view.setUint16(22,1,true); view.setUint32(24,rate,true); view.setUint32(28,rate*2,true);
        view.setUint16(32,2,true); view.setUint16(34,16,true); text(36,'data'); view.setUint32(40,count*2,true);
        for (let i=0;i<count;i++) view.setInt16(44+i*2,Math.round(16000*Math.sin(2*Math.PI*440*i/rate)),true);
        const media = new Audio(URL.createObjectURL(new Blob([data],{type:'audio/wav'})));
        media.loop=true; window.fixtureMedia=media; await media.play();
        const found=window.__soundCloudExperimentalMedia();
        if (found !== media || found.isConnected) throw new Error('Detached player not detected');
        const stream=found.mozCaptureStream(); window.context=new AudioContext();
        const source=window.context.createMediaStreamSource(stream), analyser=window.context.createAnalyser();
        const silent=window.context.createGain(); silent.gain.value=0;
        source.connect(analyser); analyser.connect(silent); silent.connect(window.context.destination);
        window.fixtureAnalyser=analyser; document.body.dataset.ready='yes';
      });
      document.querySelector('#resume').addEventListener('click',()=>window.context?.resume());
    });
    await page.click('#start');
    await page.waitForFunction(()=>document.body.dataset.ready==='yes',null,{timeout:10000});
    await page.click('#resume');
    await page.waitForFunction(()=>{ const a=new Uint8Array(window.fixtureAnalyser.frequencyBinCount); window.fixtureAnalyser.getByteFrequencyData(a); return a.some(x=>x>0); },null,{timeout:15000});
    assert.equal(await page.evaluate(()=>document.querySelectorAll('audio').length),0);
    console.log('Detached Firefox media detected and measured with a synthetic signal.');
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});