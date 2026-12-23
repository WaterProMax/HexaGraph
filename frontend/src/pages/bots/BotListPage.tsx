import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError, api } from "../../api/client";
import type { BotInstance, SkillDefinition } from "../../api/types";
import type { LoadState } from "../../components/AppShell";
import { BotAvatar } from "../../components/BotAvatar";
import { writeAvatarPreset, type BotAvatarPreset } from "../../lib/botAvatar";
import { BotForm, type ProviderOption } from "./BotForm";
import { BotWorkspace } from "./BotWorkspace";

export type BotListPageProps = { mode?: "list" | "create" | "edit" };

function slotsToOptions(models: any): ProviderOption[] {
  const slots = models?.slots;
  if (!slots || typeof slots !== "object") return [];
  return Object.entries(slots as Record<string, any>).map(([slot, value]) => ({
    slot,
    model: String(value?.model ?? ""),
  }));
}

export default function BotListPage({ mode = "list" }: BotListPageProps) {
  const params = useParams();
  const navigate = useNavigate();
  const botId = params.id || "";
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [errorText, setErrorText] = useState("");
  const [bots, setBots] = useState<BotInstance[]>([]);
  const [providers, setProviders] = useState<ProviderOption[]>([]);
  const [initial, setInitial] = useState<BotInstance | undefined>();
  const [avatarDraft, setAvatarDraft] = useState<BotAvatarPreset>({});
  const [modelCatalog, setModelCatalog] = useState<string[]>([]);
  const [reloadKey, setReloadKey] = useState(0);

  const load = useCallback(async () => {
    setLoadState("loading");
    setErrorText("");
    try {
      const [botList, models] = await Promise.all([api.bots(), api.models()]);
      const items: BotInstance[] = Array.isArray(botList?.items) ? botList.items : [];
      setBots(items);
      setProviders(slotsToOptions(models));
      if (mode === "edit") {
        const record = botId ? ((await api.bot(botId)) as BotInstance) : undefined;
        setInitial(record);
        setLoadState(record ? "ready" : "empty");
        return;
      }
      if (mode === "create") {
        setLoadState("ready");
        return;
      }
      setLoadState(items.length === 0 ? "empty" : "ready");
    } catch (err: any) {
      if (err instanceof ApiError && err.status === 403) setLoadState("forbidden");
      else {
        setErrorText(err?.message || "Bot 列表加载失败");
        setLoadState("error");
      }
    }
  }, [mode, botId]);

  useEffect(() => {
    void load();
  }, [load, reloadKey]);

  useEffect(() => {
    if (mode === "list") return;
    let active = true;
    void api
      .llmModels("dashscope", mode === "edit" ? botId || undefined : undefined)
      .then((result) => {
        if (active) setModelCatalog(Array.isArray(result?.items) ? result.items : []);
      })
      .catch(() => {
        if (active) setModelCatalog([]);
      });
    return () => {
      active = false;
    };
  }, [mode, botId]);

  const importSkill = async (url: string): Promise<SkillDefinition> =>
    (await api.importSkill(url)) as SkillDefinition;

  const submit = async (draft: Record<string, unknown>) => {
    try {
      if (mode === "create") {
        const created = (await api.createBot(draft as any)) as BotInstance | undefined;
        if (created?.bot_id && Object.keys(avatarDraft).length) {
          writeAvatarPreset(created.bot_id, avatarDraft);
        }
      } else if (botId) await api.patchBot(botId, draft as any);
      navigate("/bots");
    } catch (err: any) {
      if (err instanceof ApiError && err.status === 403) setLoadState("forbidden");
      else {
        setErrorText(err?.message || "保存失败");
        setLoadState("error");
      }
    }
  };

  const archive = async () => {
    if (!botId) return;
    try {
      await api.archiveBot(botId);
      navigate("/bots");
    } catch (err: any) {
      setErrorText(err?.message || "归档失败");
      setLoadState("error");
    }
  };

  return (
    <div className="page bot-page">
      <div className="page-head bot-page-head">
        <h1>Bot 管理</h1>
      </div>

      {loadState === "loading" && (
        <div className="well muted" data-testid="bots-loading" style={{ padding: "14px 16px" }}>
          正在加载 Bot…
        </div>
      )}
      {loadState === "error" && (
        <div className="well" data-testid="bots-error" style={{ padding: "14px 16px" }}>
          加载失败：{errorText}
          <button type="button" className="chip" style={{ marginLeft: 12 }} onClick={() => setReloadKey((n) => n + 1)}>
            重试
          </button>
        </div>
      )}
      {loadState === "forbidden" && (
        <div className="well" data-testid="bots-forbidden" style={{ padding: "14px 16px" }}>
          没有查看 Bot 的权限（403）。
        </div>
      )}
      {loadState === "empty" && mode === "list" && (
        <div className="well muted" data-testid="bots-empty" style={{ padding: "14px 16px" }}>
          还没有 Bot。先创建一个，再把它加入项目。
        </div>
      )}

      {(loadState === "ready" || loadState === "empty") && mode === "list" && (
        <>
          <div className="section-title">
            <span>全部 Bot</span>
            <span className="hint mono">{bots.length}</span>
          </div>
          <div className="grid-list">
            {bots.map((bot) => (
              <Link
                className="list-card bot-list-card"
                key={bot.bot_id}
                to={`/bots/${bot.bot_id}`}
                style={{ textDecoration: "none" }}
              >
                <BotAvatar bot={bot} size={40} />
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div className="bot-list-identity">
                    <span className="bot-list-name">{bot.display_name}</span>
                    <span className="bot-list-role">{bot.role_template}</span>
                  </div>
                  <div className="bot-list-model muted">
                    {bot.model || "未选模型"} · {bot.slot || "未选槽位"}
                  </div>
                  <div className="mono muted">
                    {bot.skill_bindings.map((binding) => `${binding.skill_id}@${binding.pinned_version}`).join(", ") ||
                      "未绑定 Skill"}
                  </div>
                </div>
                <span className={`chip status-${bot.status}`}>{bot.status}</span>
              </Link>
            ))}
          </div>
        </>
      )}

      {mode === "create" && (loadState === "ready" || loadState === "empty") && (
        <div className="bot-create-overlay" data-testid="bot-create-overlay">
          <BotForm
            mode="create"
            providerOptions={providers}
            modelCatalog={modelCatalog}
            loadState={loadState}
            onSubmit={submit}
            onImportSkill={importSkill}
            avatarDraft={avatarDraft}
            onAvatarChange={setAvatarDraft}
            onCancel={() => navigate("/bots")}
          />
        </div>
      )}
      {mode === "edit" && loadState === "ready" && initial && (
        <BotWorkspace
          bot={initial}
          providerOptions={providers}
          modelCatalog={modelCatalog}
          onImportSkill={importSkill}
          loadState={loadState}
          onSave={submit}
          onArchive={archive}
        />
      )}
    </div>
  );
}
