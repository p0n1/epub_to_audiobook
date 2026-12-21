import type { Detail, Diagnostic } from "./api/types";
import { useI18n } from "./i18n";

export const stages: Record<string, [string, string]> = {
  tts_request: ["TTS request", "语音合成请求"],
  retry: ["Retry", "重试"],
  encoding: ["Audio encoding", "音频编码"],
  publishing: ["Saving files", "保存文件"],
  planning: ["Preparation", "准备任务"],
  synthesis: ["Speech synthesis", "语音合成"],
  validation: ["Audio validation", "音频校验"],
  packaging: ["M4B packaging", "M4B 打包"],
  publication: ["Saving files", "保存文件"],
};

const reasons: Record<string, [string, string, string]> = {
  timeout: [
    "synthesis",
    "The provider timed out. Wait a moment before retrying.",
    "语音服务响应超时，请稍后再试。",
  ],
  connection_failed: [
    "synthesis",
    "Could not connect to the provider. Check server connectivity before retrying.",
    "无法连接语音服务。请检查服务器网络后重试。",
  ],
  rate_limited: [
    "synthesis",
    "The provider limited requests. Check your quota and wait before retrying.",
    "语音服务限制了请求。请检查可用额度，稍后再试。",
  ],
  authentication_failed: [
    "synthesis",
    "The provider denied access. Check credentials and permissions.",
    "语音服务拒绝访问。请检查凭据和服务权限。",
  ],
  no_audio: [
    "synthesis",
    "The provider returned no audio. Check the chapter preview and the selected voice.",
    "语音服务未返回音频。请核对章节预览和所选声音。",
  ],
  synthesis_failed: [
    "synthesis",
    "The cause is unknown. Check the provider and test one failed chapter first.",
    "具体原因未知。请检查语音服务，先选一个失败章节测试。",
  ],
  invalid_audio: [
    "validation",
    "The audio failed validation. Check the output format and FFmpeg installation.",
    "音频未通过校验。请检查输出格式和 FFmpeg 安装。",
  ],
  packaging_failed: [
    "packaging",
    "Could not create the audiobook. Check FFmpeg and free disk space.",
    "无法生成有声书。请检查 FFmpeg 和剩余磁盘空间。",
  ],
  planning_failed: [
    "planning",
    "Could not prepare the conversion. Check the book preview and settings.",
    "无法准备转换任务。请检查书籍预览和转换设置。",
  ],
  publication_failed: [
    "publication",
    "Could not save the results. Check free space and folder permissions.",
    "无法保存结果。请检查剩余空间和目录权限。",
  ],
};

function known(d: Diagnostic) {
  return (
    typeof d?.code === "string" &&
    Object.hasOwn(reasons, d.code) &&
    reasons[d.code][0] === d.stage &&
    (d.chapter_idx === null || (Number.isSafeInteger(d.chapter_idx) && d.chapter_idx > 0))
  );
}

const planningSubcodes: Record<string, [string, string]> = {
  invalid_epub: ["The EPUB is invalid or damaged. Check the input book.", "EPUB 文件无效或损坏，请检查输入书籍。"],
  missing_opencc: ["OpenCC is required for Chinese conversion. Install it or disable conversion.", "中文转换需要 OpenCC，请安装或关闭中文转换。"],
  manifest_conflict: ["The output manifest conflicts with current settings. Choose a new output folder.", "输出清单与当前设置冲突，请选择新的输出目录。"],
  unsafe_default_output: ["The default output is unsafe. Choose an explicit output folder.", "默认输出目录不安全，请指定输出目录。"],
  audio_tools_unavailable: ["Audio tools are unavailable. Install FFmpeg and retry.", "音频工具不可用，请安装 FFmpeg 后重试。"],
  unsupported_input: ["The input file or format is unsupported.", "输入文件不存在或格式不受支持。"],
};

function explain(code: string, errorCode: string | null, { t, error }: ReturnType<typeof useI18n>, subcode?: string | null) {
  const [stage, en, zh] = reasons[code];
  const specific = stage === "planning" &&
    (errorCode === "audio_tools_unavailable" || errorCode === "stale_plan");
  const knownPlanningSubcode = code === "planning_failed" &&
    typeof subcode === "string" && Object.hasOwn(planningSubcodes, subcode);
  return {
    stage: t(...stages[stage]),
    codes: knownPlanningSubcode ? code + " · " + subcode : specific ? code + " · " + errorCode : code,
    advice: knownPlanningSubcode
      ? t(...planningSubcodes[subcode!]) : specific ? error(errorCode) : t(en, zh),
  };
}

export function diagnosticLog(d: Diagnostic, errorCode: string | null, locale: ReturnType<typeof useI18n>) {
  if (!known(d)) return "";
  const { stage, codes, advice } = explain(d.code, errorCode, locale, d.subcode);
  return [stage, codes, advice].join(" · ");
}

export function JobDiagnostics({ job }: { job: Detail }) {
  const locale = useI18n();
  const { t, error } = locale;
  const groups = new Map<string, { indices: number[]; subcode?: string | null }>();
  for (const d of job.diagnostics ?? []) {
    if (!known(d)) continue;
    if (!groups.has(d.code)) groups.set(d.code, { indices: [], subcode: d.subcode });
    if (d.chapter_idx !== null) groups.get(d.code)!.indices.push(d.chapter_idx);
  }
  const failed = ["failed", "partial", "interrupted"].includes(job.status);
  return (
    <>
      {groups.size || job.diagnostics_truncated ? (
        <div role="alert" className="stack">
          {Array.from(groups, ([code, group]) => {
            const { stage, advice } = explain(code, job.error_code, locale, group.subcode);
            const indices = group.indices;
            const numbers = indices.join(t(", ", "、"));
            return (
              <div key={code}>
                <strong>
                  {stage}
                  {!!indices.length && " · " + t(
                    (indices.length === 1 ? "Chapter " : "Chapters ") + numbers,
                    "第 " + numbers + " 章",
                  )}
                </strong>
                <p>{advice}</p>
              </div>
            );
          })}
          {job.diagnostics_truncated && (
            <small>{t("Only recent failures are shown.", "仅显示最近的失败记录。")}</small>
          )}
        </div>
      ) : job.error_code ? (
        <p role="alert">{error(job.error_code)}</p>
      ) : null}
      {failed && (
        <div>
          {job.allowed_actions.includes("retry") && (
            <p>{t(
              "Retry keeps the same settings and may incur charges. Review the quote before starting.",
              "重试沿用原设置，可能产生费用。开始前请核对报价。",
            )}</p>
          )}
          <p>{t(
            "Choose Reuse settings to make changes and review a new quote for a separate job.",
            "如需修改设置，请点击“复用设置”，调整后核对新报价，再创建新任务。",
          )}</p>
        </div>
      )}
    </>
  );
}
