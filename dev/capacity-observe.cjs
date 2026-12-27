// فقط مشاهده؛ خروجی تدریجی برای حفظ نمونه‌ها در قطع اتصال، بدون چاپ محتوا یا کلیدها.
const fs=require('node:fs'),cp=require('node:child_process'),path=require('node:path');
const complete=process.argv.includes('--complete');
const out=path.resolve(__dirname,complete?'../training/reports/capacity-observation/phase-a-complete':'../training/reports/capacity-observation/phase-a-initial');
if(complete&&fs.existsSync(out))throw Error('Complete output directory must be new');
fs.mkdirSync(out,{recursive:true});
const log=path.join(out,'samples.jsonl');
if(fs.existsSync(log))throw Error('Existing observation stream must be preserved; choose a new output directory');
const args=['-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=10','-o','ServerAliveInterval=15','-o','ServerAliveCountMax=4','ats-server','python3','-',...(complete?['--complete','--watch-seconds','600']:['--seconds','300','--interval','15','--stream'])];
const child=cp.spawn('ssh',args,{windowsHide:true,stdio:['pipe','pipe','pipe']});
child.stdin.end(fs.readFileSync(path.join(__dirname,'capacity_observe.py'),'utf8'));
let buffer='',count=0,finished=false;
const timer=setTimeout(()=>{child.kill();console.error('Bounded observation deadline exceeded');process.exitCode=1;},complete?780000:365000);
child.stdout.on('data',chunk=>{buffer+=chunk.toString('utf8');let i;while((i=buffer.indexOf('\n'))>=0){const line=buffer.slice(0,i);buffer=buffer.slice(i+1);if(!line.trim())continue;try{const event=JSON.parse(line);if(!complete)fs.appendFileSync(log,JSON.stringify(event)+'\n');if(event.event==='inventory')console.log('Read-only observation started');if(event.event==='sample'){count++;if(count%4===0)console.log('Resource samples received: '+count);}if(event.event==='final'){finished=true;fs.writeFileSync(path.join(out,complete?'summary.json':'observation.json'),JSON.stringify(event,null,2));console.log(JSON.stringify(complete?{watch_seconds:event.watch.duration_seconds,windows:event.watch.windows.length,stop:event.watch.stop_reason}:{samples:event.samples.length,duration_seconds:event.duration_seconds,same_container_epoch:event.same_container_epoch,inference_requests_sent:0}));}}catch{console.error('Invalid observation record; no raw output displayed');child.kill();process.exitCode=1;}}});
child.stderr.on('data',()=>{ /* متن stderr به‌صورت خام صادر نمی‌شود. */ });
child.on('error',error=>{clearTimeout(timer);console.error('SSH process error: '+error.code);process.exitCode=1;});
child.on('close',code=>{clearTimeout(timer);if(code!==0||!finished){console.error('Observation incomplete; received samples preserved: '+count);process.exitCode=1;}});
