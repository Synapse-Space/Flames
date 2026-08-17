const { app, BrowserWindow, ipcMain, screen } = require('electron')
const fs = require('fs')
const os = require('os')
const path = require('path')

// X11 transparency requires this switch, and window creation must be
// delayed after 'ready' or the window paints opaque black on Linux.
app.commandLine.appendSwitch('enable-transparent-visuals')

const STATE_PATH = path.join(os.homedir(), '.config', 'flames', 'state.json')
const SIZE = { width: 220, height: 260 }

function loadState () {
  try {
    return JSON.parse(fs.readFileSync(STATE_PATH, 'utf8'))
  } catch {
    return {}
  }
}

let win = null

function createWindow () {
  const { width, height } = screen.getPrimaryDisplay().workAreaSize
  const st = loadState()
  const x = Number.isInteger(st.x) && st.x >= 0 ? st.x : width - SIZE.width - 20
  const y = Number.isInteger(st.y) && st.y >= 0 ? st.y : height - SIZE.height - 20

  win = new BrowserWindow({
    ...SIZE,
    x,
    y,
    transparent: true,
    frame: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: false,
    hasShadow: false,
    focusable: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true
    }
  })

  win.setAlwaysOnTop(true, 'screen-saver')
  // Click-through by default; the renderer re-enables hits over the avatar.
  win.setIgnoreMouseEvents(true, { forward: true })
  win.loadFile('index.html')

  win.on('moved', () => {
    const b = win.getBounds()
    win.webContents.send('moved', { x: b.x, y: b.y })
  })
}

ipcMain.on('hover', (_e, on) => {
  if (win) win.setIgnoreMouseEvents(!on, { forward: true })
})

app.whenReady().then(() => setTimeout(createWindow, 200))
app.on('window-all-closed', () => app.quit())
