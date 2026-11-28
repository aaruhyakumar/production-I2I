# Browser Authentication Fix

## ❌ Problem
Your browser has an **expired or invalid auth token** stored in localStorage, causing 403 FORBIDDEN errors.

## ✅ Solution Options

### **Option 1: Clear Browser Storage (Recommended)**

1. Open the app: http://localhost:5001
2. Press **F12** to open DevTools
3. Go to **Console** tab
4. Paste this command and press Enter:
   ```javascript
   localStorage.clear(); sessionStorage.clear(); location.reload();
   ```
5. The page will reload and you'll be on the landing page
6. Click **"View Demo"** or **"⚡ Demo 1-Click Access"** to login again

### **Option 2: Use Incognito/Private Window**

1. Open a **new Incognito/Private window** (Ctrl+Shift+N in Chrome/Edge)
2. Navigate to: http://localhost:5001
3. Click **"View Demo"** to login

### **Option 3: Hard Refresh**

1. Go to http://localhost:5001
2. Press **Ctrl+Shift+R** (Windows) or **Cmd+Shift+R** (Mac)
3. This will force a full page reload
4. Click **"View Demo"** to login fresh

---

## 🔍 What Happened?

- The browser stored an authentication token from a previous session
- That token is now expired or invalid
- The API correctly rejects requests with invalid tokens (403 FORBIDDEN)
- Need to clear the old token and get a fresh one via demo login

---

## ✅ After Clearing

You should see:
- ✅ No more 403 errors
- ✅ Demo login works
- ✅ Can access camps, records, and extraction features
- ✅ Full application functionality

---

**Quick Fix Command** (paste in browser console):
```javascript
localStorage.clear(); sessionStorage.clear(); location.reload();
```
