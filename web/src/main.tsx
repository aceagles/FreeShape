import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { ConnectionStore } from './net/connection'
import { watchNotchSide } from './shell/notch'
import './style.css'

const root = document.getElementById('root')
if (!root) throw new Error('#root is missing from index.html')
// which side a phone's notch is on, for the insets of shell.css (FS-78)
watchNotchSide()
const store = new ConnectionStore()
store.start()
createRoot(root).render(
  <StrictMode>
    <App store={store} />
  </StrictMode>,
)
