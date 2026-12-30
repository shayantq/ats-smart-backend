import PoolOffer,{type Rejection} from "./jobs/PoolOffer";
import { Columns3, Keyboard, ChevronLeft, ChevronRight } from "lucide-react";
import { EmptyState } from "./WorkspaceUI";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { useMutation, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import KanbanColumn from "./KanbanColumn";
import { allowedDestinations, STATUS_COLUMNS } from "../types/application";
import { useAppSelector } from "../store/hooks";
import type { ApplicationListItem, ApplicationStatus, ApplicationListResponse } from "../types/application";
import { updateApplicationStatus } from "../services/applicationsApi";
import { columnKey, useKanbanPages } from "../hooks/useKanbanPages";
import CandidateDossier from "./CandidateDossier";
import { apiRequest } from "../services/apiClient";
import { ApiError } from "../services/apiClient";

interface KanbanBoardProps {
  jobId: string;
  scope?:string;
}

export default function KanbanBoard({ jobId,scope }: KanbanBoardProps) {
  const [offers,setOffers]=useState<Rejection[]>([]);
  const queryClient = useQueryClient();
  const [draggedApplication, setDraggedApplication] = useState<ApplicationListItem | null>(null);
  const canManage = useAppSelector(state => ["Admin", "HR_Manager"].includes(state.auth.user?.role ?? ""));
  const board = useRef<HTMLDivElement>(null);
  const instructions = useId();
  const busy = useRef(false);
  const restore = useRef<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [choice, setChoice] = useState<{id:string; target:ApplicationStatus} | null>(null);
  const label = (status: ApplicationStatus) => STATUS_COLUMNS.find(column => column.value === status)?.label ?? status;

  const applicationsQueryKey = ["applications", jobId];

  const pages = useKanbanPages(jobId);
  const [overrides,setOverrides]=useState<Map<string,ApplicationListItem>>(new Map());
  const [dossier,setDossier]=useState<ApplicationListItem|null>(null);
  const dossierTrigger=useRef<Element|null>(null);
  const columnHandles=useRef(new Map<ApplicationStatus,(id:string)=>void>());
  const counts=useQuery({queryKey:["application-counts",jobId],queryFn:()=>apiRequest<Record<string,number>>('/applications/counts?job_id='+encodeURIComponent(jobId)),enabled:!!jobId});
  const applications=useMemo(()=>{
    const items=new Map<string,ApplicationListItem>();
    pages.forEach(query=>query.data?.pages.forEach(page=>page.items.forEach(item=>items.set(item.application_id,item))));
    overrides.forEach((item,id)=>items.set(id,item));return [...items.values()];
  },[...pages.map(query=>query.data),overrides]);
  const isLoading=applications.length===0 && pages.some(query=>query.isPending && !query.data);
  const isError=pages.some(query=>query.isError && !query.data);
  // گروه‌بندی کارت‌ها بر اساس ستون (وضعیت فعلی)، همگام با ترتیب STATUS_COLUMNS
  const applicationsByStatus = useMemo(() => {
    const grouped = new Map<ApplicationStatus, ApplicationListItem[]>();
    STATUS_COLUMNS.forEach((column) => grouped.set(column.value, []));
    applications.forEach((application) => {
      grouped.get(application.current_status)?.push(application);
    });
    return grouped;
  }, [applications]);

  const [stage,setStage]=useState(0);
  const jump=(index:number)=>{
    const el=board.current, target=el?.children[index];
    if(!el||!target)return;
    el.scrollTo?.({left:el.scrollLeft+target.getBoundingClientRect().right-el.getBoundingClientRect().right,behavior:"instant"});
    setStage(index);
  };
  useLayoutEffect(()=>{
    const el=board.current
    if(!el||isLoading||isError||!window.matchMedia)return
    const media=window.matchMedia("(max-width:680px)")
    const update=()=>{
      if(!media.matches)return;
      const right=el.getBoundingClientRect().right;
      const distances=Array.from(el.children,c=>Math.abs(c.getBoundingClientRect().right-right));
      const i=distances.indexOf(Math.min(...distances));if(i>=0)setStage(i);
    };
    const position=()=>{
      if(!media.matches)return;
      const i=Array.from(el.children).findIndex(c=>c.getAttribute("data-empty")==="false");
      jump(Math.max(i,0));
    };
    position();
    el.addEventListener("scroll",update,{passive:true});
    media.addEventListener?.("change",position);
    return ()=>{el.removeEventListener("scroll",update);media.removeEventListener?.("change",position)};
  },[isLoading,isError,jobId])

  function focusCard(id: string) {
    const item=applications.find(item=>item.application_id===id);
    if(item) columnHandles.current.get(item.current_status)?.(id);
    const element = Array.from(board.current?.querySelectorAll<HTMLButtonElement>('[data-move-id]') ?? []).find(button => button.dataset.moveId === id);
    element?.focus();
    element?.scrollIntoView?.({block:"nearest",inline:"nearest"});
  }
  useLayoutEffect(() => {
    if (restore.current) {
      if(!applications.some(item=>item.application_id===restore.current))return;
      if (document.activeElement === document.body || board.current?.contains(document.activeElement)) focusCard(restore.current);
      restore.current = null;
    }
  }, [applications]);
  useEffect(() => { setChoice(null); setAnnouncement(""); }, [jobId]);

  const statusMutation = useMutation({
    mutationFn: updateApplicationStatus,
    // جابه‌جایی فوری کارت روی صفحه، پیش از دریافت پاسخ سرور (برای حس واکنش‌گرا)
    onMutate: async ({ applicationId, newStatus }) => {
      await queryClient.cancelQueries({ queryKey: applicationsQueryKey });
      const original=applications.find(item=>item.application_id===applicationId);
      if(original) setOverrides(previous=>new Map(previous).set(applicationId,{...original,current_status:newStatus}));
      return {original};
    },
    // پرش غیرمجاز (400) یا هر خطای دیگر: کارت به ستون مبدا برمی‌گردد (Snap Back)
    onError: (error, _variables, context) => {
      const original = context?.original;
      restore.current = _variables.applicationId;
      setOverrides(previous=>{const next=new Map(previous);next.delete(_variables.applicationId);return next;});
      const rawMessage = error instanceof ApiError ? error.message : "خطا در ارتباط با سرور";
      const friendlyMessage =
        rawMessage === "Business Logic Violation"
          ? "این جابه‌جایی طبق قوانین ماشین وضعیت مجاز نیست."
          : rawMessage;
      setAnnouncement(`انتقال ${original?.candidate_name ?? "کارجو"} به ${label(_variables.newStatus)} ناموفق بود؛ وضعیت ${label(original?.current_status ?? _variables.currentStatus)} بازگردانده شد. ${friendlyMessage}`);
    },
    onSuccess: (_result, variables, context) => {
      const name = context?.original?.candidate_name ?? "کارجو";
      if(scope&&_result?.new_status==="Rejected"&&_result.application_id===variables.applicationId&&variables.newStatus==="Rejected"){
       setOffers(prev=>prev.some(e=>e.id===variables.applicationId)?prev:[...prev,{id:variables.applicationId,name}])
      }
      if(scope)void queryClient.invalidateQueries({queryKey:["suggested-talent",scope,jobId]});
      setAnnouncement(`وضعیت ${name} با موفقیت به ${label(variables.newStatus)} تغییر کرد.`);
    },
    // در هر دو حالت، داده را با نسخه‌ی واقعی سرور همگام می‌کنیم
    onSettled: async (_data,_error,variables) => {
      restore.current=variables.applicationId;
      await Promise.all([variables.currentStatus,variables.newStatus].map(status=>queryClient.resetQueries({queryKey:columnKey(jobId,status),exact:true})));
      setOverrides(previous=>{const next=new Map(previous);next.delete(variables.applicationId);return next;});
      void queryClient.invalidateQueries({queryKey:["application-counts",jobId]});busy.current=false;
    },
  });

  function move(application: ApplicationListItem, target: ApplicationStatus) {
    if (busy.current || !canManage) return;
    if (!allowedDestinations(application.current_status).includes(target)) {
      setAnnouncement(`انتقال ${application.candidate_name} به ${label(target)} طبق قوانین مجاز نیست.`); return;
    }
    busy.current = true;
    restore.current = application.application_id;
    setChoice(null);
    setAnnouncement(`در حال انتقال ${application.candidate_name} به ${label(target)}؛ منتظر تأیید سرور باشید.`);
    statusMutation.mutate({applicationId:application.application_id,currentStatus:application.current_status,newStatus:target});
  }
  function activate(application: ApplicationListItem) {
    if (busy.current) return;
    if (choice?.id === application.application_id) { move(application, choice.target); return; }
    const targets = canManage ? allowedDestinations(application.current_status) : [];
    if (!targets.length) { setAnnouncement(`تغییر وضعیت ${application.candidate_name} در این حالت یا با نقش شما مجاز نیست.`); return; }
    setChoice({id:application.application_id,target:targets[0]});
    setAnnouncement(`مقصد ${application.candidate_name}: ${label(targets[0])}؛ برای تأیید Enter و برای انصراف Escape را بزنید.`);
  }
  function navigate(event: KeyboardEvent<HTMLButtonElement>, application: ApplicationListItem) {
    if (choice?.id === application.application_id) {
      if (event.key === "Escape") { event.preventDefault(); setChoice(null); setAnnouncement(`انتقال ${application.candidate_name} لغو شد.`); return; }
      if (["Enter", " "].includes(event.key)) { event.preventDefault(); activate(application); return; }
      if (event.key.startsWith("Arrow")) {
        event.preventDefault();
        const targets = allowedDestinations(application.current_status);
        const direction = ["ArrowLeft","ArrowDown"].includes(event.key) ? 1 : -1;
        const target = targets[(targets.indexOf(choice.target)+direction+targets.length)%targets.length];
        setChoice({...choice,target});
        setAnnouncement(`مقصد ${application.candidate_name}: ${label(target)}؛ هنوز ثبت نشده است.`);
      }
      return;
    }
    if (!event.key.startsWith("Arrow")) return;
    event.preventDefault();
    const column = STATUS_COLUMNS.findIndex(item => item.value === application.current_status);
    const cards = applicationsByStatus.get(application.current_status) ?? [];
    const index = cards.findIndex(item => item.application_id === application.application_id);
    if (["ArrowDown","ArrowUp"].includes(event.key)) {
      const next = cards[index + (event.key === "ArrowDown" ? 1 : -1)];
      if (next) focusCard(next.application_id);
      else if(event.key==="ArrowDown") {
        const query=pages[column];
        if(query.hasNextPage) void query.loadMore().then(()=>{
          if((document.activeElement as HTMLElement)?.dataset.moveId!==application.application_id)return;
          const data=queryClient.getQueryData<InfiniteData<ApplicationListResponse>>(columnKey(jobId,application.current_status));
          const all=[...new Map(data?.pages.flatMap(page=>page.items).map(item=>[item.application_id,item])??[]).values()];
          const next=all[all.findIndex(item=>item.application_id===application.application_id)+1];
          if(next)columnHandles.current.get(application.current_status)?.(next.application_id);
        });
      }
    } else {
      const step = event.key === "ArrowLeft" ? 1 : -1;
      for (let next=column+step;next>=0&&next<STATUS_COLUMNS.length;next+=step) {
        const list = applicationsByStatus.get(STATUS_COLUMNS[next].value) ?? [];
        if (list.length) { focusCard(list[Math.min(index,list.length-1)].application_id); break; }
      }
    }
  }

  function handleDragStart(_event: DragEvent<HTMLDivElement>, application: ApplicationListItem) {
    if (!canManage || busy.current || !allowedDestinations(application.current_status).length) { _event.preventDefault(); return; }
    setDraggedApplication(application);
  }

  function handleDragEnd() {
    setDraggedApplication(null);
  }

  function handleDropOnColumn(targetStatus: ApplicationStatus) {
    if (!draggedApplication) return;

    const { application_id: applicationId, current_status: sourceStatus } = draggedApplication;
    setDraggedApplication(null);

    // رها کردن روی همان ستون مبدا: کاری انجام نمی‌شود
    if (sourceStatus === targetStatus) return;

    const application = applications.find(item => item.application_id === applicationId);
    if (application) move(application, targetStatus);
  }

  if (!jobId) {
    return (
      <EmptyState icon={Columns3} title="برای مشاهده‌ی بورد، ابتدا یک آگهی شغلی انتخاب کنید."><p>با ثبت اولین آگهی می‌توانید درخواست‌ها را در مراحل استخدام پیگیری کنید.</p></EmptyState>
    );
  }

  if (isLoading) {
    return <p role="status" className="board-wait">در حال بارگذاری بورد...</p>;
  }

  if (isError) {
    return (
      <div role="alert" className="border border-red-200 dark:border-red-400 p-6 text-sm text-red-700 dark:text-red-300">
        <p>{pages.some(p=>p.error instanceof ApiError&&p.error.status===403)?"اجازه مشاهده این درخواست‌ها را ندارید.":"خطا در دریافت لیست درخواست‌ها. اتصال به سرور را بررسی کنید."}</p>
        <button className="mt-3 border border-slate-500 px-3 py-2" onClick={()=>{pages.filter(query=>query.isError).forEach(query=>void query.refetch());}}>تلاش مجدد</button>
      </div>
    );
  }

  return (
    <>
    <label className="board-stage-switch">مرحله
    <select value={stage} onChange={e=>jump(Number(e.target.value))}>
    {STATUS_COLUMNS.map(({label,value},i)=><option key={value} value={i}>{label} · {counts.data?.[value]?.toLocaleString("fa-IR")??"…"}</option>)}
    </select></label>
    {scope&&canManage&&offers[0]&&<PoolOffer key={offers[0].id} scope={scope} event={offers[0]} done={msg=>{setOffers(prev=>prev.filter(e=>e.id!==offers[0].id));if(msg)setAnnouncement(msg)}}/>}
    <div className="board-tools">
    <details className="board-guide"><summary><Keyboard aria-hidden size={16}/> راهنمای جابه‌جایی با صفحه‌کلید</summary><p id={instructions} className="mb-4 text-caption text-muted">روی کنترل تغییر وضعیت: بالا و پایین برای کارت‌های همان ستون، چپ برای ستون بعدی و راست برای قبلی. Enter یا فاصله برای انتخاب مقصد؛ جهت‌ها برای تغییر مقصد، Enter یا فاصله برای تأیید و Escape برای انصراف. مشاهدهٔ پرونده دکمهٔ جداگانه دارد.</p></details>
    <div>{[1,-1].map(step=><button type="button" key={step} aria-label={step===1?"مراحل قبلی":"مراحل بعدی"} onClick={()=>{const el=board.current;if(el)el.scrollBy({left:step*el.clientWidth*.75})}}>{step===1?<ChevronRight size={18}/>:<ChevronLeft size={18}/>}</button>)}</div></div>
    <p role="status" aria-live="polite" aria-atomic="true" className="mb-3 text-sm text-ink">{announcement}</p>
    <div ref={board} role="region" data-testid="kanban-board" aria-describedby={instructions} aria-label="مراحل استخدام؛ برای دیدن مراحل بیشتر افقی پیمایش کنید" tabIndex={0} className="flex max-w-full min-w-0 items-start gap-3 overflow-x-auto overscroll-x-contain pb-5">
      {STATUS_COLUMNS.map((column,index) => (
        <KanbanColumn
          key={column.value}
          status={column.value}
          total={counts.data?.[column.value]}
          hasMore={pages[index].hasNextPage} fetching={pages[index].isFetchingNextPage} loadError={pages[index].isFetchNextPageError}
          onLoadMore={()=>{void pages[index].loadMore();}}
          registerFocus={handler=>{columnHandles.current.set(column.value,handler);}}
          pinnedIds={[draggedApplication?.application_id,choice?.id,dossier?.application_id].filter((id):id is string=>!!id)}
          label={column.label}
          applications={applicationsByStatus.get(column.value) ?? []}
          draggedApplicationId={draggedApplication?.application_id ?? null}
          onDragStart={handleDragStart}
          onDragEnd={handleDragEnd}
          onDropOnColumn={handleDropOnColumn}
          cardControls={application => ({onOpenDossier:()=>{dossierTrigger.current=document.activeElement;setDossier(application);},canDrag:canManage && !statusMutation.isPending && allowedDestinations(application.current_status).length>0, moveLabel:choice?.id === application.application_id ? `مقصد: ${label(choice.target)}؛ تأیید با Enter` : undefined,
            destinations: choice?.id===application.application_id && <div className="move-picker" onKeyDown={e=>{if(e.key==="Escape"){setChoice(null);setAnnouncement("انتقال لغو شد.");focusCard(application.application_id)}}}>
              <select aria-label="مرحله مقصد" value={choice.target} onChange={e=>{const target=e.target.value as ApplicationStatus;setChoice({...choice,target});setAnnouncement("مقصد "+label(target)+" انتخاب شد. برای ثبت، انتقال را تأیید کنید.")}}>
                {allowedDestinations(application.current_status).map(t=><option key={t} value={t}>{label(t)}</option>)}
              </select>
              <button onClick={()=>{setChoice(null);setAnnouncement("انتقال لغو شد.");focusCard(application.application_id)}}>انصراف</button>
            </div>,
            moveControl:{'data-move-id':application.application_id, 'aria-label':choice?.id === application.application_id ? `مقصد: ${label(choice.target)}؛ تأیید با Enter؛ ${application.candidate_name}؛ تأیید انتقال` : `تغییر وضعیت ${application.candidate_name}؛ ${label(application.current_status)}`, 'aria-describedby':instructions,
              'aria-disabled':!canManage || statusMutation.isPending || allowedDestinations(application.current_status).length===0,
              'aria-pressed':choice?.id===application.application_id,
              onClick:()=>activate(application),onKeyDown:event=>navigate(event,application)}})}
        />
      ))}
    </div>

    {dossier && <CandidateDossier application={dossier} onClose={()=>{setDossier(null);requestAnimationFrame(()=>{if(dossierTrigger.current instanceof HTMLElement && dossierTrigger.current.isConnected)dossierTrigger.current.focus();else focusCard(dossier.application_id);});}} />}
    </>
  );
}
