// The only file that talks to Firebase. Everything else uses these functions.
import { initializeApp } from "https://www.gstatic.com/firebasejs/10.14.1/firebase-app.js";
import { getAuth, GoogleAuthProvider, onAuthStateChanged, signInWithPopup, signInWithRedirect, signOut as fbSignOut }
  from "https://www.gstatic.com/firebasejs/10.14.1/firebase-auth.js";
import { getFirestore, collection, doc, getDoc, getDocs, onSnapshot, addDoc, updateDoc, deleteDoc,
  setDoc, writeBatch, serverTimestamp, query, limit } from "https://www.gstatic.com/firebasejs/10.14.1/firebase-firestore.js";
import { firebaseConfig } from "./firebase-config.js";

const app = initializeApp(firebaseConfig);
const auth = getAuth(app);
const db = getFirestore(app);

export const onUser = (cb) => onAuthStateChanged(auth, cb);
export async function signIn() {
  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: "select_account" });
  try { await signInWithPopup(auth, provider); }
  catch (e) { if (String(e.code).includes("popup")) await signInWithRedirect(auth, provider); else throw e; }
}
export const signOut = () => fbSignOut(auth);

export async function member(email) {
  const snap = await getDoc(doc(db, "members", email));
  return snap.exists() ? snap.data() : null;
}
export async function hasOwner() { return (await getDoc(doc(db, "config", "owner"))).exists(); }
export async function becomeOwner(email, name) {          // first sign-in only (see firestore.rules)
  const b = writeBatch(db);
  b.set(doc(db, "members", email), { role: "owner", name: name || "", added: serverTimestamp() });
  b.set(doc(db, "config", "owner"), { email });
  await b.commit();
}
export const watch = (name, cb, onError) =>
  onSnapshot(collection(db, name), (s) => cb(s.docs.map((d) => ({ id: d.id, ...d.data() }))), onError);
export const add = (name, data) => addDoc(collection(db, name), { ...data, updated: serverTimestamp() });
export const update = (name, id, data) => updateDoc(doc(db, name, id), { ...data, updated: serverTimestamp() });
export const remove = (name, id) => deleteDoc(doc(db, name, id));
export const addMember = (email) => setDoc(doc(db, "members", email), { role: "family", added: serverTimestamp() });
