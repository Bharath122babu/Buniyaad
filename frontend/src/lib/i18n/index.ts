import i18n from "i18next";
import { initReactI18next } from "react-i18next";

import { strings } from "./strings";
import type { Lang } from "./format";

export function initI18n(lang: Lang) {
  if (!i18n.isInitialized) {
    void i18n.use(initReactI18next).init({
      resources: { hi: { translation: strings.hi }, en: { translation: strings.en } },
      lng: lang,
      fallbackLng: "hi",
      interpolation: { escapeValue: false }, // React escapes already
      returnNull: false,
    });
  } else if (i18n.language !== lang) {
    void i18n.changeLanguage(lang);
  }
  document.documentElement.lang = lang;
  return i18n;
}

export type { Lang } from "./format";
