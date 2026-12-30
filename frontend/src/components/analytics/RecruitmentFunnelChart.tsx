/**
 * کامپوننت نمودار قیف استخدام — مصرف‌کننده‌ی GET /api/v1/analytics/funnel.
 *
 * ⚠️ تصمیم مهندسی مستند — dir="ltr" روی ظرف نمودار: کتابخانه‌ی Recharts
 * رسماً از چیدمان RTL پشتیبانی نمی‌کند؛ محاسبه‌ی مختصات Tooltip و Hit-Testing
 * ماوس روی سگمنت‌های قیف زیر یک والد RTL (صفحه‌ی این پروژه dir="rtl" است)
 * به‌درستی کار نمی‌کند. برای همین، فقط همین ظرف SVG با dir="ltr" مجزا شده تا
 * تعامل موس/Tooltip درست باشد؛ خودِ متن‌های فارسی داخل Tooltip/برچسب‌ها بدون
 * مشکل و طبق جهت طبیعی‌شان رندر می‌شوند (جهت نوشتار به‌ازای هر عنصر متنی
 * جداگانه توسط الگوریتم Bidi مرورگر تعیین می‌شود، نه توسط dir ظرف بیرونی).
 */

import { Cell, Funnel, FunnelChart, LabelList, ResponsiveContainer, Tooltip } from "recharts";
import { STATUS_COLUMNS } from "../../types/application";
import type { FunnelStageCount } from "../../types/analytics";

interface RecruitmentFunnelChartProps {
  stages: FunnelStageCount[];
}

interface FunnelDatum {
  stage: string;
  name: string;
  value: number;
  conversionFromPrevious: number | null;
  conversionFromFirst: number | null;
}

// از تیره به روشن — همان رنگ آبی اصلی پروژه (blue-700 بورد کانبان)، هرچه مرحله جلوتر روشن‌تر
const FUNNEL_COLORS = ["#334155", "#3e5068", "#475569", "#4e6079", "#56677d", "#5f6e83", "#5f6e83"];

function stageLabel(stage: string): string {
  return STATUS_COLUMNS.find((column) => column.value === stage)?.label ?? stage;
}

function roundToOneDecimal(value: number): number {
  return Math.round(value * 10) / 10;
}

function buildFunnelData(stages: FunnelStageCount[]): FunnelDatum[] {
  const firstCount = stages[0]?.count ?? 0;

  return stages.map((entry, index) => {
    const previousCount = index > 0 ? stages[index - 1].count : null;

    return {
      stage: entry.stage,
      name: stageLabel(entry.stage),
      value: entry.count,
      conversionFromPrevious:
        index === 0 ? 100 : previousCount && previousCount > 0 ? roundToOneDecimal((entry.count / previousCount) * 100) : null,
      conversionFromFirst: firstCount > 0 ? roundToOneDecimal((entry.count / firstCount) * 100) : null,
    };
  });
}

interface FunnelTooltipProps {
  active?: boolean;
  payload?: { payload: FunnelDatum }[];
}

function FunnelTooltip({ active, payload }: FunnelTooltipProps) {
  if (!active || !payload?.length) return null;
  const datum = payload[0].payload;

  return (
    <div className="rounded-lg border border-slate-200 dark:border-slate-500 bg-white dark:bg-slate-800 px-3 py-2 text-xs ">
      <p className="mb-1 font-semibold text-slate-700 dark:text-slate-200">{datum.name}</p>
      <p className="text-slate-600 dark:text-slate-300">
        تعداد کارجو: <span className="font-bold text-slate-900 dark:text-slate-200">{datum.value}</span>
      </p>
      {datum.conversionFromPrevious !== null && (
        <p className="text-slate-600 dark:text-slate-300">
          نرخ تبدیل از مرحله‌ی قبل: <span className="font-bold text-slate-900 dark:text-slate-200">٪{datum.conversionFromPrevious}</span>
        </p>
      )}
      {datum.conversionFromFirst !== null && (
        <p className="text-slate-600 dark:text-slate-300">
          نرخ تبدیل از ابتدای قیف: <span className="font-bold text-slate-900 dark:text-slate-200">٪{datum.conversionFromFirst}</span>
        </p>
      )}
    </div>
  );
}

export default function RecruitmentFunnelChart({ stages }: RecruitmentFunnelChartProps) {
  const data = buildFunnelData(stages);
  const isEmpty = data.every((entry) => entry.value === 0);

  if (isEmpty) {
    return (
      <p className="rounded-lg border border-dashed border-slate-500 dark:border-slate-500 p-6 text-center text-sm text-slate-600 dark:text-slate-300">
        هنوز هیچ درخواستی برای نمایش در قیف استخدام ثبت نشده است.
      </p>
    );
  }

  return (
    <><div dir="ltr" aria-hidden="true" className="h-80 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <FunnelChart accessibilityLayer={false}>
          <Tooltip content={<FunnelTooltip />} />
          <Funnel dataKey="value" data={data} isAnimationActive={false} nameKey="name">
            {data.map((entry, index) => (
              <Cell key={entry.stage} fill={FUNNEL_COLORS[index % FUNNEL_COLORS.length]} />
            ))}
            <LabelList dataKey="name" position="right" fill="var(--chart-text)" stroke="none" fontSize={12} />
            <LabelList dataKey="value" position="center" fill="#f1f5f9" stroke="none" fontSize={13} fontWeight={700} />
          </Funnel>
        </FunnelChart>
      </ResponsiveContainer>
    </div>
    <details className="funnel-values"><summary>جدول مراحل و نرخ تبدیل</summary>
      <table><caption className="sr-only">قیف استخدام</caption>
        <thead><tr><th>مرحله</th><th>کارجو</th><th>نسبت به قبل</th><th>نسبت به ابتدا</th></tr></thead>
        <tbody>{data.map((d,i)=><tr key={d.stage}><th scope="row">{d.name}</th><td>{d.value.toLocaleString("fa")}</td>
        <td>{!i||d.conversionFromPrevious===null?"—":d.conversionFromPrevious.toLocaleString("fa")+"٪"}</td>
        <td>{d.conversionFromFirst===null?"—":d.conversionFromFirst.toLocaleString("fa")+"٪"}</td></tr>)}</tbody>
      </table>
    </details></>
  );
}
