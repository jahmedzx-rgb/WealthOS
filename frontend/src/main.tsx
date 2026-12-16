import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import App from './App'
import { ThemeProvider } from './context/ThemeContext'
import { LanguageProvider } from './context/LanguageContext'

import './index.css'

// A tab left open during a deployment can still reference a chunk that the new
// release replaced. Recover once automatically instead of leaving a blank page.
window.addEventListener('vite:preloadError', (event) => {
  event.preventDefault()
  const storageKey = 'wealthos-last-preload-recovery'
  const lastRecovery = Number(window.sessionStorage.getItem(storageKey) ?? 0)
  if (Date.now() - lastRecovery > 10_000) {
    window.sessionStorage.setItem(storageKey, String(Date.now()))
    window.location.reload()
  }
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ThemeProvider>
      <LanguageProvider><App /></LanguageProvider>
    </ThemeProvider>
  </StrictMode>,
)
