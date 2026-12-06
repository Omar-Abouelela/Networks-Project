/**
 * crypto.js (Member 4) - symmetric end-to-end encryption for the chat.
 *
 * Uses the browser's built-in Web Crypto API (no homemade cipher):
 *   - PBKDF2 (SHA-256) turns a shared passphrase into a key
 *   - AES-GCM (256-bit) encrypts and decrypts messages
 *
 * The passphrase and the key never leave the phone. The server only
 * ever sees ciphertext.
 */

const ChatCrypto = (() => {
  // Same salt + same iterations + same passphrase => same key on every phone.
  // (The salt is public. Its job is to make the key specific to this app.)
  const SALT = new TextEncoder().encode("csen503-chat-salt-v1");
  const ITERATIONS = 100000; // slows down guessing the passphrase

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

  return { deriveKey };
})();

// Lets the same file be used by the web page (window.ChatCrypto) and by tests in Node.
if (typeof module !== "undefined") module.exports = ChatCrypto;
