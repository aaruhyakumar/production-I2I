const fs = require('fs');
const path = require('path');

const targetPath = path.join(
  __dirname,
  '..',
  'node_modules',
  'react-native-document-scanner-plugin',
  'android',
  'src',
  'main',
  'java',
  'com',
  'documentscanner',
  'DocumentScannerModule.kt'
);

if (!fs.existsSync(targetPath)) {
  console.log('[patch-document-scanner] DocumentScannerModule.kt not found, skipping.');
  process.exit(0);
}

let content = fs.readFileSync(targetPath, 'utf8');

if (content.includes('NO_ACTIVITY')) {
  console.log('[patch-document-scanner] Already patched.');
  process.exit(0);
}

const activityDecl = '    val currentActivity = reactApplicationContext.getCurrentActivity()';
const activityGuard = `    val currentActivity = reactApplicationContext.getCurrentActivity()
    if (currentActivity == null || currentActivity !is ComponentActivity || currentActivity.isFinishing || currentActivity.isDestroyed) {
      promise.reject("NO_ACTIVITY", "Current activity is not available")
      return
    }`;

if (!content.includes(activityDecl)) {
  console.warn('[patch-document-scanner] Could not find expected currentActivity declaration, skipping.');
  process.exit(0);
}

content = content.replace(activityDecl, activityGuard);

// Avoid calling promise.resolve after promise.reject on FileNotFoundException
const fnfTarget = `                    } catch (error: FileNotFoundException) {
                      promise.reject("document scan error", error.message)
                    }`;
const fnfReplacement = `                    } catch (error: FileNotFoundException) {
                      promise.reject("document scan error", error.message)
                      return@register
                    }`;
if (content.includes(fnfTarget)) {
  content = content.replace(fnfTarget, fnfReplacement);
}

// Clean up ActivityResultLauncher registration after result/failure
content = content.replace(
  '    val scannerLauncher: ActivityResultLauncher<IntentSenderRequest?> =\n      (currentActivity as ComponentActivity).activityResultRegistry.register(',
  '    lateinit var scannerLauncher: ActivityResultLauncher<IntentSenderRequest?>\n    scannerLauncher =\n      currentActivity.activityResultRegistry.register('
);

content = content.replace(
  '        {\n          result ->',
  '        { result ->'
);

content = content.replace(
  '          if (result.resultCode == Activity.RESULT_OK) {',
  '          scannerLauncher.unregister()\n          if (result.resultCode == Activity.RESULT_OK) {'
);

content = content.replace(
  '      .addOnFailureListener({ error ->\n        // document scan error\n        promise.reject("document scan error", error.message)\n      })',
  '      .addOnFailureListener({ error ->\n        scannerLauncher.unregister()\n        // document scan error\n        promise.reject("document scan error", error.message)\n      })'
);

fs.writeFileSync(targetPath, content, 'utf8');
console.log('[patch-document-scanner] Patched DocumentScannerModule.kt successfully.');
