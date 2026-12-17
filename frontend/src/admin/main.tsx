import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import AdminStandaloneApp from './AdminStandaloneApp'
import './standalone.css'

createRoot(document.getElementById('admin-root')!).render(
  <StrictMode><AdminStandaloneApp /></StrictMode>,
)
