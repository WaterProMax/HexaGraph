export type DissentOption = {
  author: string;
  text: string;
};

export type DissentQuestion = {
  text: string;
  options: DissentOption[];
  /** Index into `options`, or null when the recommendation is synthetic. */
  recommendedIndex: number | null;
  recommendation: string;
  recommendationLabel: string;
};

export type DissentChoice =
  | { kind: "recommended" }
  | { kind: "option"; index: number }
  | { kind: "other"; text: string };

export type DissentChoices = Record<number, DissentChoice>;

export const MAX_DISSENT_COMMENT = 2000;

const OPTION_RE = /方案\s*([A-Za-z0-9_-]+|[\u4e00-\u9fff]+)\s*[：:，,]?\s*(.*)$/;
const OPEN_HEADINGS = ["还没定的问题", "未确定的问题", "待定问题", "开放问题"];
const NONE_MARKER_RE = /^(?:无|没有|暂无|无待定问题)(?:[。.，,；;！!：:]|$)/;

function normalized(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** Pull "方案 Zhx ..." / "方案 Gtt ..." alternatives out of one dissent item. */
export function extractDissentOptions(item: string): DissentOption[] {
  const parts = item
    .split(/[；;\n]/)
    .map((part) => part.trim())
    .filter(Boolean);
  const options: DissentOption[] = [];
  const seen = new Set<string>();
  for (const part of parts) {
    const match = part.match(OPTION_RE);
    if (!match) continue;
    const author = match[1].trim();
    const text = match[2].trim().replace(/^[：:，,]\s*/, "");
    if (!author || !text) continue;
    const key = `${author}\u0000${text}`;
    if (seen.has(key)) continue;
    seen.add(key);
    options.push({ author, text });
  }
  return options;
}

/** Collect the "还没定的问题" bullets from the spec body, if present. */
export function extractOpenQuestions(bodyMd: string): string[] {
  const lines = bodyMd.split(/\r?\n/);
  const items: string[] = [];
  let inSection = false;
  let current = "";
  const flush = () => {
    const text = current.trim();
    if (text && !NONE_MARKER_RE.test(text)) items.push(text);
    current = "";
  };
  for (const line of lines) {
    const heading = line.match(/^\s*(#{1,6})\s+(.+?)\s*$/);
    if (heading) {
      if (inSection) break;
      if (OPEN_HEADINGS.includes(heading[2].trim())) inSection = true;
      continue;
    }
    if (!inSection) continue;
    const bullet = line.match(/^\s*(?:[-*]|\d+[.)])\s+(.*)$/);
    if (bullet) {
      flush();
      current = bullet[1].trim();
      continue;
    }
    if (!line.trim()) {
      flush();
      continue;
    }
    if (current) current += " " + line.trim();
  }
  flush();
  return items;
}

function mergeQuestions(items: string[]): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const item of items) {
    const text = item.trim();
    const key = normalized(text);
    if (!text || seen.has(key)) continue;
    seen.add(key);
    result.push(text);
  }
  return result;
}

function isActionableSuggestion(text: string): boolean {
  const clean = text.trim();
  if (/^(指出|认为)/.test(clean)) return false;
  if (/^待(用户|Leader|leader)/.test(clean) && !/确认前(按|以|采|选|使用)/.test(clean)) {
    return false;
  }
  return /(确认前按|确认前以|不做|仅|采用|默认|即可|生效|保留|降级|覆盖|脱敏|交付|实现|生成|记录)/.test(clean);
}

function genericRecommendation(item: string): string | null {
  if (/隐私字段|字段.*脱敏|脱敏.*字段/.test(item)) {
    return "手机号和学号都按最小必要原则脱敏；未列出的字段先不采集。";
  }
  if (/并发|超卖|QPS|存储与锁/.test(item)) {
    return "先按逻辑正确性交付，不承诺未实测的并发指标；开发前确认数据库唯一约束或行锁支持，确认后再补并发验收。";
  }
  if (/候补|递补/.test(item)) {
    return "候补按报名顺序自动递补并即时生效；只记录状态变化，不做确认超时回收。";
  }
  if (/身份识别|扫码|学号|人工核对/.test(item)) {
    return "离线签到只承诺同一标识不重复：采用签到码/学号+人工核对；恢复后合并去重，不承诺离线防冒签。";
  }
  if (/时间戳/.test(item)) {
    return "离线记录以服务端接收时间为准并保留客户端时间；恢复后合并去重，只承诺同一标识不重复。";
  }
  if (/离线/.test(item)) {
    return "离线记录恢复后按标识合并去重，只承诺同一标识不重复。";
  }
  if (/签到码|有效期|轮换/.test(item)) {
    return "签到码按活动绑定、当天有效；组织者可重新生成，不做全局固定码。";
  }
  if (/未脱敏|留痕|审计/.test(item)) {
    return "本版不做未脱敏查看，也不做查看留痕；后续需要可追溯时再单独加权限与审计。";
  }
  if (/验收.*(降级|口径|矛盾|指标)|我要求/.test(item)) {
    return "验收先降级为逻辑正确性，不承诺未实测的并发指标；设计阶段确认存储后再补性能验收。";
  }
  if (/(要求|降级|不承诺|缩小|不做|仅)/.test(item)) {
    return "接受该条修改要求，按更保守、可验证的口径修订规格。";
  }
  return null;
}

export function collectDissentQuestions(
  dissentItems: string[],
  bodyMd: string,
  leaderName: string,
): DissentQuestion[] {
  const merged = mergeQuestions([...dissentItems, ...extractOpenQuestions(bodyMd)]);
  const leader = normalized(leaderName).toLowerCase();
  return merged.map((text) => {
    const options = extractDissentOptions(text);
    const leaderIndex = leader
      ? options.findIndex((option) => option.author.toLowerCase() === leader)
      : -1;
    if (leaderIndex >= 0 && isActionableSuggestion(options[leaderIndex].text)) {
      return {
        text,
        options,
        recommendedIndex: leaderIndex,
        recommendation: options[leaderIndex].text,
        recommendationLabel: `${leaderName}（Leader）的建议`,
      };
    }
    const generic = genericRecommendation(text);
    if (generic !== null) {
      return {
        text,
        options,
        recommendedIndex: null,
        recommendation: generic,
        recommendationLabel: "系统建议",
      };
    }
    const actionableIndex = options.findIndex((option) => isActionableSuggestion(option.text));
    if (actionableIndex >= 0) {
      return {
        text,
        options,
        recommendedIndex: actionableIndex,
        recommendation: options[actionableIndex].text,
        recommendationLabel: `${options[actionableIndex].author} 的默认口径`,
      };
    }
    return {
      text,
      options,
      recommendedIndex: null,
      recommendation: "先按更保守、可验证的口径交付；无法确认的部分记录为设计阶段待确认项。",
      recommendationLabel: "系统建议",
    };
  });
}

export function initialDissentChoices(questions: DissentQuestion[]): DissentChoices {
  const choices: DissentChoices = {};
  questions.forEach((_, index) => {
    choices[index] = { kind: "recommended" };
  });
  return choices;
}

export function shortQuestionLabel(text: string): string {
  const head = text.split(/[：:]/, 1)[0].trim() || text;
  return head.length > 42 ? `${head.slice(0, 42)}…` : head;
}

export function buildDissentComment(
  questions: DissentQuestion[],
  choices: DissentChoices,
): string {
  const lines = ["未解决分歧处理意见："];
  questions.forEach((question, index) => {
    const choice = choices[index] ?? { kind: "recommended" };
    let answer = question.recommendation;
    if (choice.kind === "recommended" && question.recommendedIndex !== null) {
      const option = question.options[question.recommendedIndex];
      answer = `${option.author} 方案：${option.text}`;
    } else if (choice.kind === "option" && question.options[choice.index]) {
      const option = question.options[choice.index];
      answer = `${option.author} 方案：${option.text}`;
    } else if (choice.kind === "other" && choice.text.trim()) {
      answer = choice.text.trim();
    }
    lines.push(`${index + 1}. ${shortQuestionLabel(question.text)}：${answer}`);
  });
  lines.push("请按以上意见修订规格；未明确的部分按每条的默认口径执行。");
  return lines.join("\n");
}