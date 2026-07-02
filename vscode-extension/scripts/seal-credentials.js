/**
 * OWNER-ONLY tool: seals the team API key + endpoint into the extension.
 *
 * Usage:
 *   npm run compile        (once, so out/sealedCredentials.js exists)
 *   npm run seal           (prompts for the key & endpoint — typing is hidden)
 *   npm run package        (builds the .vsix with the sealed blob inside)
 *
 * The key is encrypted with AES-256-GCM and written to sealed-credentials.json
 * at the extension root. The plain key is never written to disk or shown.
 */
const fs = require("fs");
const path = require("path");
const readline = require("readline");

const extRoot = path.resolve(__dirname, "..");
const compiled = path.join(extRoot, "out", "sealedCredentials.js");

if (!fs.existsSync(compiled)) {
  console.error("out/sealedCredentials.js not found. Run `npm run compile` first.");
  process.exit(1);
}
const { seal, SEALED_FILE } = require(compiled);

/** Prompt on the terminal; when hidden=true the typed characters are masked. */
function ask(question, hidden) {
  return new Promise((resolve) => {
    const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
    if (hidden) {
      const origWrite = rl._writeToOutput.bind(rl);
      rl._writeToOutput = (s) => {
        // Show the question, mask everything the user types.
        if (s.includes(question)) {
          origWrite(s);
        } else {
          origWrite("*");
        }
      };
    }
    rl.question(question, (answer) => {
      rl.close();
      if (hidden) {
        process.stdout.write("\n");
      }
      resolve(answer.trim());
    });
  });
}

(async () => {
  console.log("── Seal team credentials into the extension ──");
  console.log("Nothing you type here is saved in plain text.\n");

  const apiKey = await ask("Anthropic API key: ", true);
  if (!apiKey) {
    console.error("No API key entered — aborting, nothing written.");
    process.exit(1);
  }
  if (!/^[\x21-\x7e]+$/.test(apiKey)) {
    console.error("The key contains spaces or unusual characters — aborting.");
    process.exit(1);
  }

  const endpoint = await ask(
    "Endpoint URL (press Enter for default https://api.anthropic.com): ",
    false
  );
  if (endpoint && !/^https?:\/\//i.test(endpoint)) {
    console.error("Endpoint must start with http:// or https:// — aborting.");
    process.exit(1);
  }

  const blob = seal({ apiKey, endpoint: endpoint || "" });
  const outFile = path.join(extRoot, SEALED_FILE);
  fs.writeFileSync(outFile, JSON.stringify(blob, null, 2) + "\n");

  console.log(`\n✅ Sealed credentials written to ${outFile}`);
  console.log("   Key length: " + apiKey.length + " chars (encrypted, not readable).");
  console.log("\nNext step:  npm run package   → builds the .vsix to share with the team.");
  console.log("To rotate the key later: re-run `npm run seal`, then `npm run package` again.");
})();
