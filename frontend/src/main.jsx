import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App.jsx'
import { startBackendWarmup } from './utils/backendWarmup'
import './index.css'

// Run once per page, outside React's render and effect lifecycle.
startBackendWarmup()

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
