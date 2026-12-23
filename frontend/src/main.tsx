import React from 'react'
import ReactDOM from 'react-dom/client'
import { App } from './app/App'
import { installChunkRecovery } from './app/chunkRecovery'
import { ThemeProvider, initThemeDom } from './app/ThemeContext'
import { AppErrorBoundary } from './components/AppErrorBoundary'
import './styles/theme.css'
import './styles/index.css'
import './styles/themeParts.css'
// Loaded after the Tailwind layers so the product's component styles win over
// preflight without any !important.
import './styles/agentos.css'
import './styles/liquidGlass.css'
import './styles/chatLiquidGlass.css'
import './styles/workspaceShellLayout.css'
import './styles/conversationPane.css'
import './styles/orinPc.css'
import './styles/live.css'
import './styles/voice-config-panel.css'
import './styles/composer-dictation.css'
import './styles/sessions.css'
import './styles/serverAuth.css'
import './styles/comfortUi.css'
import './styles/themeLayout.css'
import './styles/themeImages.css'
import './styles/bubbleShapes.css'
import './styles/protectedSurface.css'

initThemeDom()
installChunkRecovery()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <AppErrorBoundary scope="app">
      <ThemeProvider>
        <App />
      </ThemeProvider>
    </AppErrorBoundary>
  </React.StrictMode>,
)
