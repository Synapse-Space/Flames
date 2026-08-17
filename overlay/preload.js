const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('flames', {
  setHover: (on) => ipcRenderer.send('hover', on),
  onMoved: (cb) => ipcRenderer.on('moved', (_e, pos) => cb(pos))
})
