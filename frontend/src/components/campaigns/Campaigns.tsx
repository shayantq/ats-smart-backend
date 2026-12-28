import { useEffect, useState } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { apiRequest } from "../../services/apiClient";
import { pools } from "../../services/sourcingApi";
import type { Job } from "../../types/job";

const base="/campaigns/";
type Audience={ pools:string[]; skills:string[]; sources:string[]; min_years:number; job_id:string|null };
type Draft={name:string; subject:string; body:string; theme:string; audience:Audience};
type RecordRow={id:string; content:Draft; state:string; revision:number; version:number; scheduled_at:string|null};
type Preview={subject:string;html:string;audience:{total:number;registered:number;sourced:number}};
type Recipient={id:string;state:string;source:string;kind:string;attempts:number;events:Record<string,number>|null};
type Stats={groups:Group[];total:number;state:string;enabled:boolean;
  metrics:{accepted:number;delivered:number;applied:number;hired:number;trackable:number;invited:number;scheduled:number};
  trend:{day:string|null;kind:string;people:number;total:number}[]};
type Group={state:string;total:number;kind:string};
type Page<T>={items:T[];next:string|null};
const labels:Record<string,string>={
  draft:"پیش‌نویس",approved:"تأیید شده",scheduled:"زمان‌بندی شده",running:"در حال اجرا",paused:"متوقف",
  cancelled:"لغو شده",completed:"پایان‌یافته",pending:"در انتظار",claimed:"در دست پردازش",sent:"پذیرفته‌شده توسط سرور ایمیل",
  open:"بارگذاری تصویر",click:"کلیک",unsubscribe:"لغو اشتراک",bounce:"برگشتی",
  delivered:"تحویل‌شده",failed:"ناموفق",uncertain:"نامشخص",suppressed:"عدم مجوز",registered:"ثبت‌نامی",sourced:"جذب مستقیم",
  linkedin:"لینکدین",manual:"دستی",portal:"پورتال",silver_medalist:"منتخب پیشین",referral:"معرفی",unknown:"نامشخص",
};
const transitions:Record<string,string>={approve:"تأیید محتوا و مخاطبان",schedule:"ثبت زمان ارسال",pause:"توقف موقت",resume:"ادامهٔ کمپین",cancel:"لغو کمپین"};
const initial:Draft={name:"",subject:"",body:"",theme:"teal",audience:{pools:[],skills:[],sources:[],min_years:0,job_id:null}};
const input="mt-1 block w-full min-w-0 rounded-xl border border-rule bg-paper px-3 py-2 text-sm leading-7 text-ink";
const btn="rounded-xl border border-rule px-4 py-2 text-sm font-medium hover:bg-wash disabled:opacity-50";
const primary="rounded-xl bg-teal-700 px-5 py-2 text-sm font-bold text-white hover:bg-teal-800 disabled:opacity-50";
const box="min-w-0 space-y-4 rounded-2xl border border-rule bg-paper p-5";
const num=(n:number)=>n.toLocaleString("fa-IR");
const sourceName=(s:string)=>Object.prototype.hasOwnProperty.call(labels,s)?labels[s]:s;
const toggle=(v:string[],x:string)=>v.includes(x)?v.filter(y=>y!==x):[...v,x];
const post=<T,>(url:string,value:unknown,method="POST")=>apiRequest<T>(url,{method,body:JSON.stringify(value)});

function Report({row,scope}:{row:RecordRow;scope:string}){
  const url=base+row.id+"/";
  const key=["campaign-report",scope,row.id,row.revision];
  const [status,setStatus]=useState("");
  const [event,setEvent]=useState("");
  const stats=useQuery({queryKey:key,queryFn:()=>apiRequest<Stats>(url+"statistics/"),refetchInterval:row.state==="draft"?false:5000});
  const list=useInfiniteQuery({queryKey:[...key,"people",status,event],initialPageParam:"",refetchInterval:10000,
    queryFn:({pageParam})=>apiRequest<Page<Recipient>>(url+"recipients/?status="+status+"&engagement="+event+(pageParam?"&cursor="+pageParam:"")),
    getNextPageParam:p=>p.next??undefined});
  const history=useQuery({queryKey:[...key,"history"],queryFn:()=>apiRequest<{version:number;content:Draft}[]>(url+"versions/")});
  if(stats.isError||list.isError||history.isError)return <p role="alert">گزارش دریافت نشد.</p>;
  if(!stats.data)return <p role="status">دریافت گزارش…</p>;
  const {metrics,groups,total,state,trend}=stats.data;
  const remaining=groups.reduce((n,g)=>n+(["pending","claimed"].includes(g.state)?g.total:0),0);
  const totals=trend.filter(e=>!e.day);
  const daily=trend.filter(e=>e.day);
  const peak=Math.max(1,...daily.map(e=>e.total));
  return <section className={box}>
    <h3 className="font-bold">گزارش مخاطبان · {num(stats.data.total)} نفر</h3>
    <div className="grid gap-3 sm:grid-cols-3">{stats.data.groups.map(g=>
      <div key={g.state+g.kind} className="rounded-xl bg-wash p-3 text-sm">
        {labels[g.kind]} · {labels[g.state]}<strong className="block text-xl">{num(g.total)}</strong>
      </div>)}</div>
    {total>0&&<>
      <p role="status">{labels[state]} · تعیین تکلیف {num(total-remaining)} از {num(total)} گیرنده</p>
      <progress className="w-full accent-teal-600" aria-label="پیشرفت پردازش" max={total} value={total-remaining}/>
      {metrics.scheduled>0&&<p>از گیرندگان در انتظار، موعد ارسال برای {num(metrics.scheduled)} نفر هنوز نرسیده است.</p>}
      {!stats.data.enabled&&<p>ارسال گروهی در این محیط غیرفعال است.</p>}
      <h4 className="font-bold">مسیر جذب</h4>
      <div className="grid gap-3 sm:grid-cols-4">{[["پذیرش سرور ایمیل",metrics.accepted],["تحویل تأییدشده",metrics.delivered],
        ["پذیرش دعوت و ثبت درخواست",metrics.applied],["استخدام",metrics.hired]].map(([label,count])=>
        <div key={label} className="rounded-xl border border-rule p-3 text-sm">{label}<strong className="block text-xl">{num(Number(count))}</strong></div>)}</div>
      <p className="text-sm text-muted">فقط درخواست‌های ثبت‌شده با دعوت همین کمپین محاسبه می‌شوند. تأیید تحویل به گزارش سرویس ایمیل وابسته است.</p>
      {metrics.invited>0&&<div className="space-y-2 rounded-xl bg-wash p-3">
        <h4>قیف تبدیل دعوت‌ها</h4>
        {([["دعوت پیوندشده",metrics.invited],["ثبت درخواست",metrics.applied],["استخدام",metrics.hired]] as const).map(([label,n])=>
          <div className="text-sm" key={label}>{label} · {num(n)} نفر · {(n/metrics.invited).toLocaleString("fa-IR",{style:"percent",maximumFractionDigits:1})}
          <div className="mt-1 h-2 rounded bg-teal-600" style={{width:Math.min(100,n*100/metrics.invited)+"%"}}/></div>)}
      </div>}
      <h4 className="font-bold">تعامل مشاهده‌شده · {num(metrics.trackable)} پیام با مجوز رهگیری</h4>
      <p className="text-sm text-muted">تصاویر و پیوندها ممکن است خودکار بارگیری شوند. این اعداد تعامل انسانی را تأیید نمی‌کنند.</p>
      <div className="flex flex-wrap gap-2">{["open","click","unsubscribe","bounce"].map(k=>{
        const x=totals.find(e=>e.kind===k);
        return <button key={k} className={btn} aria-pressed={event===k} onClick={()=>{setStatus("");setEvent(k);}}>
          <strong>{labels[k]} · {num(x?.people??0)} نفر</strong><span className="block">{num(x?.total??0)} رویداد</span></button>;
      })}</div>
      {daily.length>0&&<div className="max-h-60 space-y-3 overflow-auto"><h4>روند روزانه به وقت تهران</h4>
        {daily.map(e=><div key={e.day!+e.kind} className="text-sm">
        {new Date(e.day!+"T00:00:00").toLocaleDateString("fa-IR")} · {labels[e.kind]} · {num(e.total)} رویداد برای {num(e.people)} نفر
        <div className="mt-1 h-2 rounded-full bg-teal-600" style={{width:100*e.total/peak+"%"}}/></div>)}</div>}
      <div className="grid gap-3 sm:grid-cols-2"><label>وضعیت ارسال<select className={input} value={status} onChange={e=>setStatus(e.target.value)}>
        <option value="">همه</option>{[...new Set(groups.map(g=>g.state))].map(s=><option key={s} value={s}>{labels[s]}</option>)}</select></label>
      <label>نوع تعامل<select className={input} value={event} onChange={e=>setEvent(e.target.value)}><option value="">همه</option>
        {["open","click","unsubscribe","bounce","delivered"].map(s=><option key={s} value={s}>{labels[s]}</option>)}</select></label></div>
    </>}
    {!stats.data.total && <p className="text-sm text-muted">فهرست نهایی پس از تأیید ثبت می‌شود.</p>}
    <details open={!!(status||event)}><summary className="cursor-pointer">وضعیت هر گیرنده</summary>
      {list.data?.pages[0].items.length===0&&<p>گیرنده‌ای با این شرایط وجود ندارد.</p>}
      {list.data?.pages.flatMap(p=>p.items).map(r=><div key={r.id} className="flex flex-wrap justify-between gap-2 border-b border-rule py-2 text-sm">
        <span>{num(r.attempts)} تلاش {Object.entries(r.events??{}).map(([k,v])=>" · "+labels[k]+" "+num(v))}</span>
        <bdi>{r.id.slice(0,8)}</bdi><span>{labels[r.kind]} · <bdi>{sourceName(r.source)}</bdi></span><span>{labels[r.state]}</span>
      </div>)}
      {list.hasNextPage&&<button className={btn} onClick={()=>void list.fetchNextPage()}>گیرندگان بیشتر</button>}
    </details>
    <details><summary className="cursor-pointer">تاریخچهٔ نسخه‌ها</summary>
      {history.data?.map(v=><div className="break-words border-b border-rule py-3" key={v.version}>
        <strong>نسخهٔ {num(v.version)} · {v.content.subject}</strong><p className="whitespace-pre-wrap">{v.content.body}</p>
      </div>)}</details>
  </section>;
}

export default function Campaigns({scope,jobs}:{scope:string;jobs:Job[]}){
  const [row,setRow]=useState<RecordRow>();
  const [editing,setEditing]=useState(false);
  const [draft,setDraft]=useState(initial);
  const [skills,setSkills]=useState("");
  const [preview,setPreview]=useState<Preview>();
  const [date,setDate]=useState("");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");
  const [confirm,setConfirm]=useState("");
  const [goal,setGoal]=useState("opportunities");
  const [tone,setTone]=useState("formal");
  const [idea,setIdea]=useState<{subject:string;body:string}>();
  const groups=useQuery({queryKey:["campaign-pools",scope],queryFn:()=>pools()});
  const sources=useQuery({queryKey:["campaign-sources",scope],queryFn:()=>apiRequest<string[]>(base+"sources/")});
  const list=useInfiniteQuery({queryKey:["campaign-list",scope],initialPageParam:"",
    refetchInterval:editing?false:15000,
    queryFn:({pageParam})=>apiRequest<Page<RecordRow>>(base+(pageParam?"?cursor="+pageParam:"")),
    getNextPageParam:p=>p.next??undefined});
  const audience=draft.audience;
  const locked=row!==undefined&&row.state!=="draft";
  const live=useQuery({queryKey:["campaign-live",scope,row?.id],enabled:editing&&locked&&!!row&&["scheduled","running"].includes(row.state),
    queryFn:()=>apiRequest<RecordRow>(base+row!.id+"/"),refetchInterval:5000});
  useEffect(()=>{
    const data=live.data;
    if(data&&row&&data.id===row.id&&!busy&&(data.revision>row.revision||
        (data.revision===row.revision&&row.state==="scheduled"&&data.state==="running"))){
      setRow(data);setConfirm("");
    }
  },[live.data,row,busy]);
  function open(item?:RecordRow){
    setEditing(true);setRow(item);setDraft(item?.content??initial);setSkills(item?.content.audience.skills.join("، ")??"");
    setPreview(undefined);setError("");setNotice("");setConfirm("");setDate("");setIdea(undefined);
  }
  function change(patch:Partial<Draft>){setDraft({...draft,...patch});setPreview(undefined);setConfirm("");setNotice("");}
  function segment(patch:Partial<Audience>){change({audience:{...audience,...patch}});}
  const content={...draft,audience:{...audience,skills:skills.split(/[,،]/).map(s=>s.trim()).filter(Boolean)}};
  const dirty=!row||JSON.stringify(content)!==JSON.stringify(row.content);
  async function run(op:string){
    if(busy)return;
    setBusy(true);setError("");setNotice("");
    try{
      if(op==="ai"){
        setIdea(await post(base+"generate/",{goal,tone}));
        setNotice("پیشنهاد آماده است. قبل از استفاده، درستی متن را بررسی کنید.");
      }else if(op==="preview"){
        setPreview(await post(base+"preview/",content));
      }else{
        const result=op==="save"? await post<RecordRow>(row?base+row.id+"/":base,
          row?{...content,revision:row.revision}:content,row?"PUT":"POST"):
          await post<RecordRow>(base+row!.id+"/"+op+"/",{revision:row!.revision,
            ...(op==="schedule"?{scheduled_at:new Date(date).toISOString()}:{})});
        open(result);setNotice("تغییرات ثبت شد.");void list.refetch();
      }
    }catch(e){setError(e instanceof Error && /[آ-ی]/.test(e.message)?e.message:"اطلاعات و زمان واردشده را بررسی کنید و دوباره تلاش کنید.");}
    finally{setBusy(false);}
  }
  return <section dir="rtl" className="space-y-5 text-ink">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div><h2 className="text-xl font-bold">کمپین‌های جذب</h2><p className="mt-1 text-sm text-muted">ارتباط با استعدادهایی که دریافت پیام را پذیرفته‌اند</p></div>
      {editing?<button className={btn} disabled={busy} onClick={()=>{setEditing(false);void list.refetch();}}>فهرست کمپین‌ها</button>:
        <button className={primary} onClick={()=>open()}>کمپین جدید</button>}
    </div>
    {!editing?<div className="space-y-3">
      {list.isPending?<p role="status">در حال بارگذاری…</p>:list.isError?<button className={btn} onClick={()=>void list.refetch()}>دریافت دوبارهٔ فهرست</button>:
        !list.data?.pages[0].items.length?<p className={box}>هنوز کمپینی ثبت نشده است.</p>:null}
      {list.data?.pages.flatMap(p=>p.items).map(item=><button key={item.id} onClick={()=>open(item)}
        className="flex w-full flex-wrap items-center justify-between gap-3 rounded-2xl border border-rule p-5 text-right hover:bg-wash">
        <span className="min-w-0 break-words"><strong>{item.content.name}</strong><span className="mt-1 block text-sm text-muted">{item.content.subject}</span></span>
        <span className="rounded-full bg-wash px-3 py-1 text-sm">{labels[item.state]} · نسخهٔ {num(item.version)}</span>
      </button>)}
      {list.hasNextPage&&<button className={btn} onClick={()=>void list.fetchNextPage()}>کمپین‌های بیشتر</button>}
    </div>:<>
    <div className="grid min-w-0 gap-5 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
      <fieldset disabled={busy||locked} className={box}>
        <legend className="px-2 font-bold">۱. مخاطبان و شرایط</legend>
        <label className="block">نام کمپین<input className={input} value={draft.name} onChange={e=>change({name:e.target.value})}/></label>
        <div>استخرهای استعداد</div>
        {groups.isError?<button className={btn} onClick={()=>void groups.refetch()}>دریافت دوبارهٔ استخرها</button>:
          groups.data?.length===0?<p>در بخش جذب استعداد یک استخر فعال بسازید.</p>:null}
        <div className="max-h-48 space-y-2 overflow-auto">{groups.data?.map(p=>
          <label key={p.id} className="flex items-center gap-2 break-words"><input type="checkbox" checked={audience.pools.includes(p.id)}
            onChange={()=>segment({pools:toggle(audience.pools,p.id)})}/>{p.name}</label>)}</div>
        <label className="block">مهارت‌های الزامی، جداشده با ویرگول<input className={input} value={skills} onChange={e=>{setSkills(e.target.value);change({});}}/></label>
        <label className="block">حداقل سابقه به سال<input className={input} type="number" min="0" step="0.5" value={audience.min_years}
          onChange={e=>segment({min_years:Number(e.target.value)})}/></label>
        <label className="block">فرصت شغلی<select className={input} value={audience.job_id??""} onChange={e=>segment({job_id:e.target.value||null})}>
          <option value="">عمومی</option>{jobs.map(j=><option key={j.job_id} value={j.job_id}>{j.title}</option>)}</select></label>
        <p className="text-sm text-muted">برای آگهی انتخابی، درخواست‌های قبلی همان آگهی کنار گذاشته می‌شوند.</p>
        {jobs.find(j=>j.job_id===audience.job_id)?.skills_required?.length ? <button className={btn} onClick={()=>{
          const required=jobs.find(j=>j.job_id===audience.job_id)?.skills_required??[];
          setSkills([...new Set([...content.audience.skills,...required])].join("، "));change({});
        }}>افزودن مهارت‌های آگهی</button>:null}
        <p>منبع عضویت · خالی یعنی همه</p>
        {sources.isError&&<button className={btn} onClick={()=>void sources.refetch()}>دریافت دوبارهٔ منابع</button>}
        <div className="flex flex-wrap gap-3">{[...new Set([...(sources.data??[]),...audience.sources])].map(s=>
          <label key={s}><input type="checkbox" checked={audience.sources.includes(s)} onChange={()=>segment({sources:toggle(audience.sources,s)})}/> <bdi>{sourceName(s)}</bdi></label>)}</div>
      </fieldset>
      <fieldset className={box} disabled={busy||locked}>
        <legend className="px-2 font-bold">۲. دستیار نگارش</legend>
        <label className="block">هدف<select className={input} value={goal} onChange={e=>{setIdea(undefined);setGoal(e.target.value);}}>
          <option value="opportunities">معرفی فرصت شغلی</option><option value="news">خبرنامه</option><option value="community">حفظ ارتباط</option></select></label>
        <label className="block">لحن<select className={input} value={tone} onChange={e=>{setIdea(undefined);setTone(e.target.value);}}>
          <option value="formal">رسمی</option><option value="friendly">صمیمی</option></select></label>
        <p className="text-sm leading-7 text-muted">فقط هدف و لحن به هوش مصنوعی ارسال می‌شوند. نام‌ها هنگام آماده‌سازی ایمیل در سامانه جای‌گذاری می‌شوند.</p>
        <button className={btn} aria-busy={busy} onClick={()=>void run("ai")}>پیشنهاد متن با هوش مصنوعی</button>
        {busy&&<p role="status">در حال پردازش…</p>}
        {idea&&<div className="space-y-3 rounded-xl bg-wash p-4 leading-7"><strong>{idea.subject}</strong><p>{idea.body}</p>
          <button className={btn} onClick={()=>change({subject:idea.subject,body:idea.body})}>جایگزینی متن و موضوع</button></div>}
      </fieldset>
      <fieldset disabled={busy||locked} className={box}>
        <legend className="px-2 font-bold">۳. محتوای ایمیل</legend>
        <label className="block">موضوع<input className={input} value={draft.subject} onChange={e=>change({subject:e.target.value})}/></label>
        <label className="block">متن پیام<textarea rows={8} className={input} value={draft.body} onChange={e=>change({body:e.target.value})}/></label>
        <div className="flex flex-wrap gap-2">{[["name","نام مخاطب"],["organization","سازمان"],["job","عنوان آگهی"]].map(([key,title])=>
          <button key={key} className={btn} onClick={()=>change({body:draft.body+" {{"+key+"}}"})}>+ {title}</button>)}</div>
        <p className="text-sm text-muted">برچسب‌های مجاز بدون ویژگی <bdi>p, br, strong, em, ul, ol, li, h2</bdi></p>
        <label className="block">رنگ قالب<select className={input} value={draft.theme} onChange={e=>change({theme:e.target.value})}>
          <option value="teal">سبزآبی</option><option value="indigo">نیلی</option></select></label>
      </fieldset>
      <div className={box}>
        <h3 className="font-bold">۴. پیش‌نمایش و تأیید</h3>
        <div className="flex flex-wrap gap-2">
          {!locked&&<button className={primary} disabled={busy||!dirty} onClick={()=>void run("save")}>ذخیرهٔ پیش‌نویس</button>}
          <button className={btn} disabled={busy} onClick={()=>void run("preview")}>پیش‌نمایش ایمیل</button>
        </div>
        {preview&&<>
          <p>مخاطبان مجاز فعلی: {num(preview.audience.total)} نفر · ثبت‌نامی {num(preview.audience.registered)} · جذب مستقیم {num(preview.audience.sourced)}</p>
          <strong className="block break-words">{preview.subject}</strong>
          <p className="text-sm text-muted">پایین پیام، پیوند ورود یا بررسی دعوت فعال و لغو اشتراک اضافه می‌شود. ثبت تعامل فقط با مجوز جداگانه انجام می‌شود.</p>
          <iframe title="نمونهٔ ایمیل" sandbox="" srcDoc={preview.html} className="h-64 w-full rounded-xl border border-rule bg-white"/>
        </>}
        {row&&<>
          <p>{labels[row.state]} · نسخهٔ {num(row.version)}</p>
          {row.scheduled_at&&<p>{new Date(row.scheduled_at).toLocaleString("fa-IR")}</p>}
          {row.state==="approved"&&<label className="block">زمان ارسال به وقت دستگاه<input dir="ltr" type="datetime-local" className={input} value={date} onChange={e=>setDate(e.target.value)}/></label>}
          <div className="flex flex-wrap gap-2">{[
            ...(row.state==="draft"&&preview?.audience.total&&!dirty?["approve"]:[]),
            ...(row.state==="approved"&&date?["schedule"]:[]),
            ...(["scheduled","running"].includes(row.state)?["pause"]:[]),
            ...(row.state==="paused"?["resume"]:[]),
            ...(!["cancelled","completed"].includes(row.state)?["cancel"]:[]),
          ].map(op=><button key={op} disabled={busy} className={btn} onClick={()=>setConfirm(op)}>{transitions[op]}</button>)}</div>
          {confirm&&<div className="space-y-3 rounded-xl bg-wash p-3">
            <p>{transitions[confirm]} انجام شود؟ {confirm==="approve"&&"پس از تأیید، ویرایش محتوا و فهرست مخاطبان بسته می‌شود."}</p>
            <button disabled={busy} className={primary} onClick={()=>void run(confirm)}>تأیید نهایی</button>
            <button className="mx-3" disabled={busy} onClick={()=>setConfirm("")}>انصراف</button>
          </div>}
          {locked&&<p className="text-sm text-muted">وضعیت پردازش و تعامل‌ها در گزارش پایین صفحه به‌روز می‌شود.</p>}
        </>}
      </div>
    </div>
    <p role="status">{busy?"در حال پردازش…":notice}</p>
    {error&&<p role="alert" className="text-red-700 dark:text-red-300">{error}</p>}
    {row&&<Report key={row.id} row={row} scope={scope}/>}
    </>}
  </section>;
}
