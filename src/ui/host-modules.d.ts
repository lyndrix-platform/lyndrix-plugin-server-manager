// Ambient declarations for modules the host shell provides at runtime
// (window.__lyndrix_react_i18next, see vite.ui.config.ts externals). They are
// not installed in this repository, so the type checker needs this surface.
declare module 'react-i18next' {
  export interface TFunction {
    (key: string, options?: Record<string, unknown>): string
  }
  export interface I18nLike {
    language?: string
    resolvedLanguage?: string
  }
  export function useTranslation(ns?: string): { t: TFunction; i18n: I18nLike }
}
