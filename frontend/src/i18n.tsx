import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";

export type Lang = "en" | "zh";
type Preference = "eta_lang" | "eta_theme" | "eta_studio_prefs_v1";
export function read(key: Preference) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
export function save(key: Preference, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* Private browsing may disable storage. */
  }
}
const Language = createContext<{
  lang: Lang;
  setLang: (next: Lang) => void;
  toggle: () => void;
}>({
  lang: "en",
  setLang: () => {},
  toggle: () => {},
});
export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, set] = useState<Lang>(() => {
    const saved = read("eta_lang");
    return saved === "zh" || saved === "en"
      ? saved
      : /^zh/i.test(navigator.language)
        ? "zh"
        : "en";
  });
  useEffect(() => {
    document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
  }, [lang]);
  function setLang(next: Lang) {
    save("eta_lang", next);
    set(next);
  }
  function toggle() {
    setLang(lang === "zh" ? "en" : "zh");
  }
  return (
    <Language.Provider value={{ lang, setLang, toggle }}>
      {children}
    </Language.Provider>
  );
}

const terms: Record<string, string> = {
  "No synthesis required": "无需合成音频",
  "Local OpenAI-compatible preset": "使用本地兼容 OpenAI 的预设",
  "Check pricing with the configured endpoint operator.":
    "请向当前服务端点的运营方确认费用。",
  "Rough estimate. Actual cost depends on audio tokens.":
    "仅为粗略估算，实际费用取决于音频令牌数。",
  "Gemini TTS pricing depends on audio token output; check current Google AI pricing.":
    "Gemini TTS 按输出音频令牌数计费，请参考 Google AI 最新价格。",
  log_started: "任务已开始",
  log_chapter_started: "开始合成",
  log_chapter_completed: "合成完成",
  log_chapter_skipped: "已跳过",
  log_chapter_failed: "合成失败",
  log_completed: "任务已完成",
  log_partial: "任务部分完成",
  log_cancelled: "任务已取消",
  log_failed: "任务失败",
  queued: "排队中",
  running: "进行中",
  cancelling: "正在取消",
  cancelled: "已取消",
  failed: "失败",
  interrupted: "已中断",
  partial: "部分完成",
  succeeded: "成功",
  pending: "等待中",
  started: "已开始",
  completed: "已完成",
  skipped: "已跳过",
  parsing: "解析中",
  synthesizing: "合成中",
  packaging: "打包中",
  publishing: "正在保存",
  free: "免费",
  estimated: "预估费用",
  unknown: "费用未知",
  live: "在线",
  fallback: "备用",
  catalog: "内置列表",
  retry: "重试",
  cancel: "取消",
  delete: "删除",
  auto: "自动",
  tag_text: "标题标签",
  first_few: "开头文字",
  single: "单换行",
  double: "双换行",
  none: "不处理",
  keep: "保留",
  remove: "删除",
  inline: "插入正文",
  t2s: "繁体转简体",
  s2t: "简体转繁体",
  remove_endnotes: "删除尾注",
  remove_reference_numbers: "删除引用编号",
  remove_urls: "删除网址",
  language: "朗读语言",
  voice_name: "声音",
  voice_rate: "语速",
  voice_volume: "音量",
  voice_pitch: "音调",
  break_duration: "停顿时长 (ms)",
  output_format: "输出格式",
  endpoint_id: "服务端点",
  model_name: "模型",
  speed: "语速",
  instructions: "朗读提示",
  deployment: "部署方式",
  model_id: "模型编号",
  quality: "音质",
  piper_speaker: "说话人",
  piper_noise_scale: "噪声强度",
  piper_noise_w_scale: "音长变化",
  piper_length_scale: "时长系数",
  piper_sentence_silence: "句间停顿（秒）",
  "Available for gpt-4o-mini-tts and its dated variants":
    "适用于 gpt-4o-mini-tts 及其带日期的版本",
  "Up to 299 characters for Chinese, Japanese or Korean":
    "中文、日文或韩文最多 299 个字符",
};
const english: Record<string, string> = {
  language: "Narration language",
  log_started: "Job started",
  log_chapter_started: "Synthesis started",
  log_chapter_completed: "Synthesis completed",
  log_chapter_skipped: "Skipped",
  log_chapter_failed: "Synthesis failed",
  log_completed: "Job completed",
  log_partial: "Job partially completed",
  log_cancelled: "Job cancelled",
  log_failed: "Job failed",
  auto: "Automatic",
  double: "Double line break",
  single: "Single line break",
  keep: "Keep footnotes",
  none: "None",
  remove: "Remove footnotes",
  break_duration: "Break duration (ms)",
  voice_rate: "Voice rate",
  voice_pitch: "Pitch",
  voice_volume: "Volume",
  speed: "Speed",
  instructions: "Instructions",
  piper_speaker: "Speaker",
  piper_noise_scale: "Noise scale",
  piper_noise_w_scale: "Phoneme variability",
  piper_length_scale: "Length scale",
  piper_sentence_silence: "Sentence pause",
  endpoint_id: "Endpoint",
  t2s: "Traditional to simplified",
  s2t: "Simplified to traditional",
  tag_text: "Heading text",
  first_few: "Opening words",
  inline: "Insert in text",
  remove_urls: "Remove URLs",
};
const errors: Record<string, [string, string]> = {};
function problem(codes: string, en: string, zh: string) {
  for (const code of codes.split(" ")) errors[code] = [en, zh];
}
problem(
  "ui_credentials_disabled",
  "This server disables credential editing. Set credentials in the server environment.",
  "服务器已禁用凭据编辑，请通过服务器环境变量配置凭据。",
);
problem(
  "env_managed",
  "This field is managed by the server environment. Reopen Settings to refresh it.",
  "此项由服务器环境变量管理，请重新打开凭据设置以刷新状态。",
);
problem(
  "invalid_region",
  "Enter an Azure region code such as eastus or eastasia.",
  "请输入 Azure 区域代码，例如 eastus 或 eastasia。",
);
problem(
  "invalid_token invalid_bearer",
  "Invalid token. Check it and try again.",
  "令牌无效，请核对后重试。",
);
problem(
  "login_throttled",
  "Too many attempts. Wait a minute and try again.",
  "尝试次数过多，请一分钟后再试。",
);
problem(
  "authentication_required csrf_failed conflicting_credentials",
  "Please sign in again.",
  "请重新登录。",
);
problem(
  "output_conflict output_active output_busy ownership_conflict manifest_conflict",
  "Output folder in use or incompatible. Choose another folder.",
  "输出目录被占用或不兼容，请更换目录。",
);
problem(
  "cost_acknowledgement_required",
  "Accept the potential charges to continue.",
  "请确认可能产生的费用。",
);
problem(
  "stale_inspection inspection_required stale_plan config_changed source_changed",
  "The book or settings changed. Inspect the book again.",
  "书籍或设置已更改，请重新解析。",
);
problem(
  "output_shared",
  "Files are shared with retries or in use. Delete just the record.",
  "文件正在使用或与重试任务共享。请仅删除记录。",
);
problem(
  "unsafe_deletion unexpected_files",
  "The server cannot safely remove these files. Delete just the record.",
  "无法安全删除文件，请仅删除记录。",
);
problem("job_active", "Wait for the job to finish first.", "请等待任务结束。");
problem(
  "queue_full",
  "Queue full. Try again when a job finishes.",
  "队列已满，请等待其他任务完成后重试。",
);
problem(
  "invalid_epub inspection_failed",
  "Cannot read this EPUB. Check the file and try again.",
  "无法读取此 EPUB，请检查文件后重试。",
);
problem(
  "invalid_rules",
  "Check your search and replace rules.",
  "请检查查找和替换规则。",
);
problem(
  "not_configured provider_unavailable provider_not_found",
  "Check the provider configuration on the server.",
  "请检查服务器上的语音服务配置。",
);
problem(
  "discovery_failed",
  "Using backup choices because the live list is unavailable.",
  "无法获取在线列表，已使用备用选项。",
);
problem(
  "book_not_found",
  "Book not found. Upload the EPUB again.",
  "找不到书籍，请重新上传 EPUB。",
);
problem(
  "job_deleted job_not_found",
  "This job no longer exists.",
  "任务已不存在。",
);
problem("worker_limit", "Reduce the number of workers.", "请减少并发数。");
problem(
  "unsafe_output invalid_output_subdir",
  "Choose a valid output folder name.",
  "请输入有效的输出目录名。",
);
problem("invalid_subset", "Select valid chapters.", "请选择有效章节。");
problem(
  "invalid_voice invalid_speaker",
  "Select a different voice or speaker.",
  "请重新选择声音或说话人。",
);
problem(
  "invalid_language",
  "Choose a supported language.",
  "请选择支持的语言。",
);
problem(
  "invalid_model invalid_model_options model_not_installed",
  "Choose an available model and check its settings.",
  "请选择可用模型并检查设置。",
);
problem(
  "invalid_endpoint invalid_deployment invalid_choices invalid_option invalid_plan invalid_request",
  "Check your conversion settings and try again.",
  "请检查转换设置后重试。",
);
problem(
  "raw_m4b",
  "Select an M4B-compatible audio format.",
  "请选择兼容 M4B 的音频格式。",
);
problem(
  "no_cover artifact_not_found archive_unavailable unsafe_file file_unavailable artifact_replaced not_found",
  "File unavailable. Refresh and try again.",
  "文件不可用，请刷新后重试。",
);
problem(
  "storage_unavailable",
  "Server storage unavailable. Try again later.",
  "服务器存储不可用，请稍后重试。",
);
problem(
  "inspection_busy upload_busy",
  "Server busy. Try again shortly.",
  "服务器繁忙，请稍后重试。",
);
problem(
  "inspection_timeout",
  "Book inspection timed out. Try a smaller file.",
  "解析超时，请尝试较小的文件。",
);
problem(
  "upload_too_large book_too_large body_too_large headers_too_large",
  "This request exceeds the server size limit.",
  "请求超出服务器大小限制。",
);
problem(
  "invalid_upload file_required one_file_required multipart_required invalid_multipart duplicate_disposition",
  "Choose a single EPUB file.",
  "请选择一个 EPUB 文件。",
);
problem(
  "idempotency_conflict idempotency_key_required invalid_cursor invalid_host method_not_allowed invalid_query",
  "Request rejected. Refresh the page and try again.",
  "请求被拒绝，请刷新页面后重试。",
);
problem(
  "conversion_failed conversion_partial conversion_interrupted",
  "Conversion incomplete.",
  "转换未完成。",
);
problem(
  "session_storage",
  "Enable session storage to submit safely. No request was sent.",
  "请启用会话存储以安全提交。本次请求未发送。",
);
problem(
  "audio_tools_unavailable",
  "The server can’t run the audio tools needed for this conversion. Check the FFmpeg installation and PATH on the server, then restart the service and try again.",
  "服务器无法运行本次转换所需的音频工具。请检查服务器上的 FFmpeg 安装和 PATH，重启服务后再试。",
);
problem(
  "http_error",
  "Request failed. Check your connection and retry.",
  "请求失败，请检查连接后重试。",
);

export function useI18n() {
  const { lang, setLang, toggle } = useContext(Language);
  const t = (en: string, zh: string) => (lang === "zh" ? zh : en);
  function term(key: string, fallback?: string) {
    const dictionary = lang === "zh" ? terms : english;
    if (Object.hasOwn(dictionary, key)) return dictionary[key];
    return fallback ?? key.replaceAll("_", " ");
  }
  function languageLabel(provider: string) {
    return provider === "openai" || provider === "gemini"
      ? t("Text segmentation language", "文本分段语言")
      : term("language");
  }
  function error(value: string) {
    const [code, field] = value.split(":");
    if (code.startsWith("invalid_rule_line_"))
      return (
        t("Invalid rule on line ", "规则有误，行号 ") + code.split("_").at(-1)
      );
    const message = Object.hasOwn(errors, code) ? errors[code] : undefined;
    return (
      (message
        ? t(...message)
        : t("Request failed", "请求失败") + " (" + code + ")") +
      (field ? " · " + term(field) : "")
    );
  }
  return { lang, setLang, toggle, t, term, error, languageLabel };
}
