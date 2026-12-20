import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import LanguageDetector from 'i18next-browser-languagedetector';

import bg from './bg.json';
import en from './en.json';
import { loadParts, mergeDeep } from './parts';

// RC90 WP-00: the per-package label files (i18n/parts/wp-<NN>.<lang>.json) over the base files
const parts = loadParts();

const savedLang = localStorage.getItem('lang');

i18n
  .use(LanguageDetector)
  .use(initReactI18next)
  .init({
    resources: {
      bg: { translation: mergeDeep(bg, ...parts.bg) },
      en: { translation: mergeDeep(en, ...parts.en) },
    },
    lng: savedLang || 'bg',
    fallbackLng: 'en',
    interpolation: {
      escapeValue: false,
    },
    detection: {
      order: ['localStorage', 'navigator'],
      caches: ['localStorage'],
      lookupLocalStorage: 'lang',
    },
  });

export default i18n;
