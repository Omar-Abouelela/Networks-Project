/**
 * crypto.js (Member 4) - symmetric end-to-end encryption for the chat.
 *
 * Uses the browser's built-in Web Crypto API (no homemade cipher):
 *   - PBKDF2 (SHA-256) turns a shared passphrase into a key
 *   - AES-GCM (256-bit) encrypts and decrypts messages
 *   - Optional AAD (additional authenticated data) ties each ciphertext to its
 *     chat and sender, so the server cannot move a valid ciphertext to another
 *     chat or pretend it came from someone else.
 *
 * The passphrase and the key never leave the phone. The server only
 * ever sees ciphertext.
 *
 * Needs a secure context (HTTPS or localhost): crypto.subtle does not exist on
 * plain http://<LAN-IP> pages.
 */

const ChatCrypto = (() => {
  // Same salt + same iterations + same passphrase => same key on every phone.
  // (The salt is public. Its job is to make the key specific to this app.)
  const SALT = new TextEncoder().encode("csen503-chat-salt-v2");
  // OWASP's 2023 guidance for PBKDF2-HMAC-SHA256. The key is derived once per
  // passphrase and then cached, so the one-time delay on a phone is acceptable.
  const ITERATIONS = 600000;

  /**
   * Turn a passphrase into an AES-GCM key.
   * Returns a CryptoKey that can be used for encrypt() and decrypt().
   */
  async function deriveKey(passphrase) {
    // Step 1: wrap the passphrase bytes as raw key material for PBKDF2.
    const material = await crypto.subtle.importKey(
      "raw",
      new TextEncoder().encode(passphrase),
      "PBKDF2",
      false,
      ["deriveKey"]
    );
    // Step 2: stretch it into a 256-bit AES-GCM key.
    return crypto.subtle.deriveKey(
      { name: "PBKDF2", salt: SALT, iterations: ITERATIONS, hash: "SHA-256" },
      material,
      { name: "AES-GCM", length: 256 },
      false, // key cannot be exported (read out) from the browser
      ["encrypt", "decrypt"]
    );
  }

  // ---- helpers: ciphertext is bytes, but chat messages are JSON text, so we
  // ---- convert bytes <-> base64 text to send them safely.
  function toBase64(bytes) {
    let binary = "";
    for (const b of bytes) binary += String.fromCharCode(b);
    return btoa(binary);
  }

  function fromBase64(text) {
    const binary = atob(text);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes;
  }

  // AES-GCM parameters; additionalData is only added when an AAD string is given.
  function gcmParams(iv, aad) {
    const params = { name: "AES-GCM", iv };
    if (aad !== undefined && aad !== null && aad !== "") {
      params.additionalData = new TextEncoder().encode(String(aad));
    }
    return params;
  }

  /**
   * Encrypt a text message.
   * `aad` (optional) is a string that must be identical when decrypting, such as
   * "group:team1|from:alice". It is authenticated but NOT secret or sent.
   * Returns { ciphertext, iv } (both base64 text), ready to put in the JSON
   * message fields "ciphertext" and "iv".
   */
  async function encrypt(key, plaintext, aad) {
    // A fresh random 12-byte IV for EVERY message. Reusing an IV with the
    // same key breaks AES-GCM's security, so never reuse it.
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const data = new TextEncoder().encode(plaintext); // UTF-8: handles Arabic, quotes, \n
    const encrypted = await crypto.subtle.encrypt(gcmParams(iv, aad), key, data);
    return { ciphertext: toBase64(new Uint8Array(encrypted)), iv: toBase64(iv) };
  }

  /**
   * Decrypt a message. Returns the original text.
   * Throws an error if the key is wrong, the message was changed, or the AAD
   * does not match (AES-GCM checks integrity, not just secrecy).
   */
  async function decrypt(key, ciphertext, iv, aad) {
    const decrypted = await crypto.subtle.decrypt(
      gcmParams(fromBase64(iv), aad),
      key,
      fromBase64(ciphertext)
    );
    return new TextDecoder().decode(decrypted);
  }

  return { deriveKey, encrypt, decrypt };
})();

// Lets the same file be used by the web page (window.ChatCrypto) and by tests in Node.
if (typeof module !== "undefined") module.exports = ChatCrypto;
