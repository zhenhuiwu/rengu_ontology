/**
 * 全站唯一的主题来源。组件里不准手写 font-size / font-weight / 颜色 / 圆角 / 阴影，
 * 一律用这里的 token（antd 组件）或 styles/tokens.css 里的 CSS 变量与工具类（自写元素）。
 *
 * 工作台字号：12 时间与角标 · 13 次要信息与按钮 · 14 正文/表格/表单/导航 · 16 区块标题 · 20 页面标题。
 * 常规内容使用400字重，交互标题使用500，必要强调使用600。
 * 颜色：一种品牌蓝 + 灰阶；绿/橙/红只用于状态。海军蓝是整页换肤，不是只换顶栏。
 */
import { reactive, ref } from 'vue';
import { theme as antdTheme } from 'ant-design-vue';
import type { ThemeConfig } from 'ant-design-vue/es/config-provider/context';

export const FONT_FAMILY =
  '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", "Helvetica Neue", Arial, sans-serif';

export const FONT_SIZES = { aux: 12, secondary: 13, body: 14, section: 16, page: 20, kpi: 24 } as const;
export const FONT_WEIGHTS = { regular: 400, strong: 600 } as const;

export type Chrome = 'light' | 'navy';

/** 白色界面。g1 是面板，g3 是页面底。 */
const LIGHT = {
  brand: '#1f5fd1',
  brandText: '#1f5fd1',
  brandBg: '#e8effb',
  mark: '#212D4B',
  g1: '#ffffff',
  g2: '#fafafa',
  g3: '#f5f5f5',
  g4: '#f0f0f0',
  g5: '#e5e6e8',
  g6: '#d9d9d9',
  g7: '#bfbfbf',
  g8: '#6E6E6E',
  g9: '#595959',
  g10: '#262626',
  warningBg: '#fff7e6',
} as const;

/** 海军蓝使用项目指定的画布、面板与浮层色板。 */
const NAVY = {
  brand: '#2563EB',
  brandText: '#93C5FD',
  brandBg: '#243A66',
  mark: '#ffffff',
  g1: '#212D4B',
  g2: '#1D2845',
  g3: '#19233C',
  g4: '#2B395D',
  g5: '#3A4C70',
  g6: '#4E638D',
  g7: '#8EA0C0',
  g8: '#B7C4DA',
  g9: '#D5DEEE',
  g10: '#F4F7FC',
  warningBg: '#332917',
} as const;

export const BRAND = LIGHT.brand;

/** 图表和画布读这个对象。切换配色时就地更新，computed 会跟着重算。 */
export const colors = reactive({ ...LIGHT });
export const GRAY = colors;

/** 状态色，只用于状态（标签、圆点、告警），不做装饰 */
export const STATUS = { success: '#237804', warning: '#b45309', error: '#cf1322', info: BRAND } as const;
export const NAVY_STATUS = { success: '#4ADE80', warning: '#FBBF24', error: '#FCA5A5', info: '#93C5FD' } as const;
export const statusColors = reactive({ ...STATUS });

/**
 * 时间线 / 状态节点语义色（全站统一，只有三种状态色 + 选中蓝）：
 *   normal    灰：正常、已完成（包括成功）
 *   attention 橙：需要关注（预警；“结果未知 · 待对账”也用橙，配问号图标区分）
 *   failed    红：失败
 *   current   蓝：仅用于当前选中的节点
 * 不用紫色、绿色做时间线节点。CSS 变量同名：--tl-normal / --tl-attention / --tl-failed / --tl-current
 */
export const TIMELINE_TONES = { normal: LIGHT.g7, attention: STATUS.warning, failed: STATUS.error, current: BRAND } as const;
export type TimelineTone = keyof typeof TIMELINE_TONES;
/** 业务状态 → 时间线语义色。unknown（结果未知）按“需要关注”处理 */
export const timelineTone = (status?: string, selected = false): TimelineTone => {
  if (selected) return 'current';
  if (status === 'error' || status === 'failed') return 'failed';
  if (status === 'warn' || status === 'warning' || status === 'unknown') return 'attention';
  return 'normal';
};

const CHROME_KEY = 'ui-vue:chrome';
const OVERLAY_SHADOW = '0 12px 32px rgba(15, 23, 42, 0.14)';

const typeTokens = {
  fontFamily: FONT_FAMILY,
  fontSize: 14,
  fontSizeSM: 12,
  fontSizeLG: 16,
  fontSizeXL: 20,
  fontSizeHeading1: 20,
  fontSizeHeading2: 20,
  fontSizeHeading3: 16,
  fontSizeHeading4: 16,
  fontSizeHeading5: 14,
  fontWeightStrong: 600,
  controlHeight: 28,
  controlHeightSM: 24,
  controlHeightLG: 32,
  borderRadius: 6,
  borderRadiusLG: 10,
  borderRadiusSM: 5,
  borderRadiusXS: 3,
  borderRadiusOuter: 12,
  wireframe: false,
  boxShadow: OVERLAY_SHADOW,
  boxShadowSecondary: OVERLAY_SHADOW,
  boxShadowTertiary: 'none' as const,
  motionDurationMid: '0.15s',
  motionDurationSlow: '0.2s',
};

const sharedComponents = {
  Button: { controlHeight: 28, controlHeightSM: 24, fontSize: 13, paddingContentHorizontal: 12, defaultShadow: 'none', primaryShadow: 'none', dangerShadow: 'none' } as Record<string, unknown>,
  Table: { borderRadius: 0, borderRadiusLG: 0, cellFontSize: 14, cellFontSizeSM: 14, cellPaddingBlock: 11, cellPaddingBlockSM: 9, cellPaddingInline: 16, cellPaddingInlineSM: 12, headerBorderRadius: 0 } as Record<string, unknown>,
  Card: { boxShadowTertiary: 'none', borderRadiusLG: 12 } as Record<string, unknown>,
  Tag: { fontSizeSM: 12 } as Record<string, unknown>,
  Avatar: { textFontSize: 14, textFontSizeSM: 14, textFontSizeLG: 16 } as Record<string, unknown>,
  Form: { labelFontSize: 13, itemMarginBottom: 16, verticalLabelPadding: '0 0 6px' } as Record<string, unknown>,
  Input: { controlHeight: 28 } as Record<string, unknown>,
  Select: { controlHeight: 28, optionFontSize: 14, optionHeight: 32 } as Record<string, unknown>,
  Tabs: { titleFontSize: 14, titleFontSizeSM: 14, horizontalItemPadding: '10px 0', horizontalItemGutter: 24 } as Record<string, unknown>,
  Pagination: { itemSize: 28, itemSizeSM: 24, fontSize: 13 } as Record<string, unknown>,
};

export const lightTheme: ThemeConfig = {
  token: {
    colorPrimary: LIGHT.brand,
    colorInfo: LIGHT.brand,
    colorLink: LIGHT.brand,
    colorSuccess: STATUS.success,
    colorWarning: STATUS.warning,
    colorError: STATUS.error,
    colorTextBase: LIGHT.g10,
    colorBgLayout: LIGHT.g3,
    colorBorder: LIGHT.g6,
    colorBorderSecondary: LIGHT.g4,
    colorSplit: LIGHT.g4,
    ...typeTokens,
  },
  components: {
    ...sharedComponents,
    Layout: { colorBgHeader: LIGHT.g1, colorBgBody: LIGHT.g3 },
    Menu: {
      colorItemBgSelected: LIGHT.brandBg,
      colorItemTextSelected: LIGHT.brand,
      colorGroupTitle: LIGHT.g8,
      radiusItem: 4,
      itemMarginInline: 8,
      colorSubItemBg: LIGHT.g1,
      controlHeightLG: 36,
    } as Record<string, unknown>,
  },
};

export const navyTheme: ThemeConfig = {
  algorithm: antdTheme.darkAlgorithm,
  token: {
    colorPrimary: NAVY.brand,
    colorPrimaryText: '#93C5FD',
    colorPrimaryTextHover: '#BFDBFE',
    colorPrimaryTextActive: '#60A5FA',
    colorInfo: NAVY.brand,
    colorLink: '#93C5FD',
    colorLinkHover: '#BFDBFE',
    colorLinkActive: '#60A5FA',
    colorPrimaryBg: NAVY.brandBg,
    colorTextPlaceholder: '#9FB0CE',
    colorInfoText: '#93C5FD',
    colorSuccess: '#16A34A',
    colorSuccessText: NAVY_STATUS.success,
    colorWarning: '#D97706',
    colorWarningText: NAVY_STATUS.warning,
    colorError: '#DC2626',
    colorErrorText: NAVY_STATUS.error,
    colorTextBase: NAVY.g10,
    colorText: NAVY.g10,
    colorTextSecondary: NAVY.g9,
    colorTextTertiary: NAVY.g8,
    colorBgBase: NAVY.g1,
    colorBgLayout: NAVY.g3,
    colorBgContainer: NAVY.g1,
    colorBgElevated: NAVY.g4,
    colorBorder: NAVY.g5,
    colorBorderSecondary: NAVY.g4,
    colorSplit: NAVY.g4,
    ...typeTokens,
  },
  components: {
    ...sharedComponents,
    Layout: { colorBgHeader: NAVY.g1, colorBgBody: NAVY.g3 },
    Modal: { contentBg: NAVY.g4, headerBg: NAVY.g4, footerBg: NAVY.g4 } as Record<string, unknown>,
    Menu: {
      colorItemBg: NAVY.g1,
      colorItemBgSelected: NAVY.brandBg,
      colorItemText: NAVY.g9,
      colorItemTextSelected: '#ffffff',
      colorItemTextHover: '#ffffff',
      colorItemBgHover: 'rgba(255,255,255,0.06)',
      colorGroupTitle: NAVY.g8,
      radiusItem: 4,
      itemMarginInline: 8,
      colorSubItemBg: NAVY.g1,
      controlHeightLG: 36,
    } as Record<string, unknown>,
    Table: { ...sharedComponents.Table, headerBg: NAVY.g2, colorBgContainer: NAVY.g1 } as Record<string, unknown>,
    Pagination: { ...sharedComponents.Pagination, itemActiveBg: NAVY.brandBg } as Record<string, unknown>,
    Tabs: { ...sharedComponents.Tabs, itemColor: NAVY.g8, itemHoverColor: NAVY.g10, itemSelectedColor: NAVY.g10, inkBarColor: '#93C5FD' } as Record<string, unknown>,
  },
};

/** 兼容旧引用。运行时主题由 App.vue 按 chrome 选择。 */
export const theme = lightTheme;

export const chrome = ref<Chrome>('light');

function readChrome(): Chrome {
  try { return localStorage.getItem(CHROME_KEY) === 'navy' ? 'navy' : 'light'; } catch { return 'light'; }
}

export const CHART_PALETTE_LIGHT = ['#1f5fd1', '#3b82f6', '#0ea5e9', '#14b8a6', '#d97706', '#64748b'] as const;
export const CHART_PALETTE_NAVY = ['#2563EB', '#60A5FA', '#38BDF8', '#2DD4BF', '#FBBF24', '#94A3B8'] as const;

export interface ChartThemeTokens {
  color: readonly string[];
  textStyle: { fontFamily: string; fontSize: number; color: string };
  tooltip: {
    backgroundColor: string;
    borderColor: string;
    borderWidth: number;
    textStyle: { color: string; fontFamily: string; fontSize: number };
    extraCssText: string;
  };
  legend: {
    textStyle: { color: string; fontFamily: string; fontSize: number };
    pageTextStyle: { color: string };
    pageIconColor: string;
    pageIconInactiveColor: string;
  };
  axis: {
    axisLineColor: string;
    splitLineColor: string;
    axisLabelColor: string;
    axisPointerColor: string;
  };
}

/** 统一双主题 ECharts 视觉令牌（浅色品牌蓝 #1f5fd1 / 海军蓝 #2563EB · #212D4B · #19233C）。 */
export function buildChartTheme(isDark: boolean): ChartThemeTokens {
  const palette = isDark ? NAVY : LIGHT;
  return {
    color: isDark ? CHART_PALETTE_NAVY : CHART_PALETTE_LIGHT,
    textStyle: { fontFamily: FONT_FAMILY, fontSize: FONT_SIZES.aux, color: palette.g9 },
    tooltip: {
      backgroundColor: isDark ? NAVY.g4 : LIGHT.g1,
      borderColor: palette.g5,
      borderWidth: 1,
      textStyle: { color: palette.g10, fontFamily: FONT_FAMILY, fontSize: FONT_SIZES.aux },
      extraCssText: isDark
        ? 'box-shadow: 0 10px 28px rgba(4, 10, 26, 0.48); border-radius: 8px; font-variant-numeric: tabular-nums;'
        : 'box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12); border-radius: 8px; font-variant-numeric: tabular-nums;',
    },
    legend: {
      textStyle: { color: palette.g9, fontFamily: FONT_FAMILY, fontSize: FONT_SIZES.aux },
      pageTextStyle: { color: palette.g8 },
      pageIconColor: palette.g9,
      pageIconInactiveColor: palette.g6,
    },
    axis: {
      axisLineColor: palette.g5,
      splitLineColor: isDark ? 'rgba(148, 163, 184, 0.14)' : 'rgba(15, 23, 42, 0.08)',
      axisLabelColor: palette.g8,
      axisPointerColor: palette.brand,
    },
  };
}

export function applyChrome(next: Chrome) {
  const palette = next === 'navy' ? NAVY : LIGHT;
  Object.assign(colors, palette);
  Object.assign(statusColors, next === 'navy' ? NAVY_STATUS : STATUS);
  chrome.value = next;
  if (typeof document !== 'undefined') {
    document.documentElement.style.colorScheme = next === 'navy' ? 'dark' : 'light';
    if (next === 'navy') document.documentElement.dataset.chrome = 'navy';
    else delete document.documentElement.dataset.chrome;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', palette.g3);
  }
  try { localStorage.setItem(CHROME_KEY, next); } catch { /* 隐私模式 */ }
}

if (typeof document !== 'undefined') applyChrome(readChrome());
