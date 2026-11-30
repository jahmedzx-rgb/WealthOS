
import {
  createContext,
  useContext,
  useEffect,
  useState,
} from 'react'

import type { ReactNode } from 'react'
import { updateUiPreferences } from '../services/accountService'

type Theme = 'light' | 'dark'

type ThemeContextValue = {
  theme: Theme
  setTheme: (theme: Theme) => void
  toggleTheme: () => void
}

const ThemeContext = createContext<ThemeContextValue>({
  theme: 'light',
  setTheme: () => {},
  toggleTheme: () => {},
})

function getInitialTheme(): Theme {
  const storedTheme = localStorage.getItem('theme')

  return storedTheme === 'dark'
    ? 'dark'
    : 'light'
}

export function ThemeProvider({
  children,
}: {
  children: ReactNode
}) {
  const [theme, setTheme] =
    useState<Theme>(getInitialTheme)

  useEffect(() => {
    document.documentElement.dataset.theme = theme

  }, [theme])

  function toggleTheme() {
    const previous = theme
    const next = theme === 'light' ? 'dark' : 'light'
    setTheme(next)
    void updateUiPreferences({ theme: next }).catch(() => setTheme(previous))
  }

  return (
    <ThemeContext.Provider
      value={{
        theme,
        setTheme,
        toggleTheme,
      }}
    >
      {children}
    </ThemeContext.Provider>
  )
}

export function useTheme() {
  return useContext(ThemeContext)
}
