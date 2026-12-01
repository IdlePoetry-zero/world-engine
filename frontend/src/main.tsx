import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { RenderErrorBoundary } from './components/RenderErrorBoundary'
import './index.css'
import App from './App.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <RenderErrorBoundary>
      <App />
    </RenderErrorBoundary>
  </StrictMode>,
)
