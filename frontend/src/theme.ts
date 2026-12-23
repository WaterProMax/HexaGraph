import type { ThemeConfig } from "antd";

export const FONT_SANS =
  '"Funnel Sans", -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif';
export const FONT_MONO = '"Geist Mono", ui-monospace, "SF Mono", Menlo, monospace';

export const theme: ThemeConfig = {
  token: {
    colorPrimary: "#0066fa",
    colorInfo: "#0066fa",
    colorSuccess: "#12a150",
    colorWarning: "#f76808",
    colorError: "#e40014",
    colorText: "#122d42",
    colorTextSecondary: "#304b60",
    colorTextTertiary: "#405c71",
    colorTextPlaceholder: "#526f83",
    colorTextDisabled: "#60788b",
    colorBorder: "#c2ddea",
    colorBorderSecondary: "#dcebf3",
    colorBgLayout: "#f5fbff",
    colorBgContainer: "#f6fdff",
    colorBgElevated: "#f2fbff",
    colorFillTertiary: "rgba(92,159,194,0.07)",
    colorFillSecondary: "rgba(92,159,194,0.12)",
    fontFamily: FONT_SANS,
    fontFamilyCode: FONT_MONO,
    fontSize: 13,
    borderRadius: 16,
    borderRadiusSM: 12,
    borderRadiusLG: 24,
    controlHeight: 36,
    controlHeightSM: 30,
    boxShadow: "0 12px 36px -14px rgba(26,92,133,0.2), inset 0 1px 0 #fff",
    boxShadowSecondary: "0 10px 28px -12px rgba(26,92,133,0.18)",
  },
  components: {
    Button: {
      defaultShadow: "none",
      primaryShadow: "0 1px 2px rgba(0,102,250,0.25)",
      dangerShadow: "none",
      fontWeight: 500,
      paddingInlineSM: 10,
      borderRadius: 999,
      borderRadiusSM: 999,
      borderRadiusLG: 999,
    },
    Input: { activeShadow: "0 0 0 3px rgba(0,102,250,0.14)" },
    Select: { optionSelectedBg: "#d8eefb", optionSelectedColor: "#0054b8", optionActiveBg: "#e8f5fc" },
    Tag: { defaultBg: "#e8f4fa", defaultColor: "#304b60", borderRadiusSM: 999 },
    Card: { headerFontSize: 13 },
    Table: { headerBg: "#e7f3fa", headerColor: "#304b60", headerSplitColor: "transparent", rowHoverBg: "#edf8fe" },
    Message: { contentPadding: "8px 14px" },
  },
};
