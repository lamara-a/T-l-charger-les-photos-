import base64
import json
import os
import ssl
import threading
import time
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.lang import Builder
from kivy.utils import platform

try:
    import certifi
    CONTEXTE_SSL = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    CONTEXTE_SSL = ssl.create_default_context()

ANDROID = platform == "android"
if ANDROID:
    from android.runnable import run_on_ui_thread
    from jnius import autoclass, PythonJavaClass, java_method

    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    WebView = autoclass("android.webkit.WebView")
    WebViewClient = autoclass("android.webkit.WebViewClient")
    CookieManager = autoclass("android.webkit.CookieManager")
    LayoutParams = autoclass("android.widget.FrameLayout$LayoutParams")
    Scanner = autoclass("android.media.MediaScannerConnection")

    class Retour(PythonJavaClass):
        """Reçoit le résultat du JavaScript."""
        __javainterfaces__ = ["android/webkit/ValueCallback"]
        __javacontext__ = "app"

        def __init__(self, fonction):
            super().__init__()
            self.fonction = fonction

        @java_method("(Ljava/lang/Object;)V")
        def onReceiveValue(self, valeur):
            self.fonction(valeur)
else:
    def run_on_ui_thread(fonction):
        return fonction

# Cherche la plus grande image visible à l'écran
JS_IMAGE = """
(function() {
  var meilleure = "", surface = 0;
  var images = document.images;
  for (var i = 0; i < images.length; i++) {
    var r = images[i].getBoundingClientRect();
    var l = Math.min(r.right, window.innerWidth) - Math.max(r.left, 0);
    var h = Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0);
    if (l > 0 && h > 0 && l * h > surface) {
      surface = l * h;
      meilleure = images[i].currentSrc || images[i].src;
    }
  }
  return meilleure;
})()
"""

KV = """
BoxLayout:
    orientation: "vertical"

    BoxLayout:
        size_hint_y: None
        height: dp(52)
        padding: dp(4)
        spacing: dp(4)
        Button:
            text: "<"
            size_hint_x: None
            width: dp(44)
            on_release: app.retour()
        TextInput:
            id: adresse
            hint_text: "Adresse ou recherche"
            multiline: False
            on_text_validate: app.aller()
        Button:
            text: "OK"
            size_hint_x: None
            width: dp(52)
            on_release: app.aller()

    Widget:

    Label:
        id: statut
        text: "Touchez une photo pour l'agrandir, puis Télécharger"
        size_hint_y: None
        height: dp(48)
        text_size: self.width - dp(12), self.height
        halign: "center"
        valign: "middle"
        shorten: True

    Button:
        id: bouton
        text: "Télécharger la photo"
        size_hint_y: None
        height: dp(56)
        on_release: app.chercher_image()
"""


def extension_image(d):
    if d.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if d.startswith(b"\x89PNG"):
        return ".png"
    if d.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if d[:4] == b"RIFF" and d[8:12] == b"WEBP":
        return ".webp"
    return None


class NavigateurApp(App):
    webview = None

    def build(self):
        Window.bind(on_keyboard=self.touche)
        return Builder.load_string(KV)

    def on_start(self):
        if not ANDROID:
            self.statut("Le navigateur fonctionne seulement dans l'APK Android")
            return
        from android.permissions import request_permissions, Permission
        request_permissions([Permission.WRITE_EXTERNAL_STORAGE])
        Clock.schedule_once(lambda dt: self.creer_navigateur(), 0.5)

    def on_pause(self):
        return True

    @run_on_ui_thread
    def creer_navigateur(self):
        activite = PythonActivity.mActivity
        vue = WebView(activite)
        reglages = vue.getSettings()
        reglages.setJavaScriptEnabled(True)
        reglages.setDomStorageEnabled(True)
        vue.setWebViewClient(WebViewClient())  # reste dans l'application
        params = LayoutParams(-1, -1)
        haut = int(self.root.children[-1].height)
        bas = int(self.root.ids.statut.height + self.root.ids.bouton.height)
        params.setMargins(0, haut, 0, bas)
        activite.addContentView(vue, params)
        vue.loadUrl("https://www.google.com/imghp")
        self.webview = vue

    def aller(self):
        texte = self.root.ids.adresse.text.strip()
        if not texte:
            return
        if texte.startswith(("http://", "https://")):
            url = texte
        elif "." in texte and " " not in texte:
            url = "https://" + texte
        else:
            url = "https://www.google.com/search?tbm=isch&q=" + quote_plus(texte)
        self.charger(url)

    @run_on_ui_thread
    def charger(self, url):
        if self.webview:
            self.webview.loadUrl(url)

    @run_on_ui_thread
    def retour(self):
        if self.webview and self.webview.canGoBack():
            self.webview.goBack()

    def touche(self, fenetre, code, *args):
        if code == 27 and ANDROID:  # bouton retour du téléphone
            self.retour()
            return True
        return False

    def chercher_image(self):
        if not self.webview:
            self.statut("Navigateur non disponible")
            return
        self.root.ids.bouton.disabled = True
        self.statut("Recherche de la photo...")
        self.lancer_js()

    @run_on_ui_thread
    def lancer_js(self):
        self.rappel = Retour(self.image_trouvee)  # garder une référence
        self.webview.evaluateJavascript(JS_IMAGE, self.rappel)

    @run_on_ui_thread
    def image_trouvee(self, valeur):
        url = json.loads(valeur) if valeur else ""
        if not url:
            self.terminer("Aucune photo visible sur cette page")
            return
        entetes = {
            "User-Agent": self.webview.getSettings().getUserAgentString(),
            "Referer": self.webview.getUrl(),
        }
        cookies = CookieManager.getInstance().getCookie(url)
        if cookies:
            entetes["Cookie"] = cookies
        threading.Thread(target=self.enregistrer, args=(url, entetes), daemon=True).start()

    def enregistrer(self, url, entetes):
        try:
            if url.startswith("data:image"):
                donnees = base64.b64decode(url.split(",", 1)[1])
            elif url.startswith(("http://", "https://")):
                requete = Request(url, headers=entetes)
                with urlopen(requete, timeout=20, context=CONTEXTE_SSL) as reponse:
                    donnees = reponse.read(30 * 1024 * 1024 + 1)
                if len(donnees) > 30 * 1024 * 1024:
                    raise ValueError("Image de plus de 30 Mo")
            else:
                raise ValueError("Ce type d'image ne peut pas être téléchargé")

            extension = extension_image(donnees[:12])
            if not extension:
                raise ValueError("Format d'image non pris en charge")

            dossier = "/storage/emulated/0/Pictures/MesPhotos"
            try:
                os.makedirs(dossier, exist_ok=True)
                chemin = os.path.join(dossier, f"photo_{int(time.time() * 1000)}{extension}")
                with open(chemin, "wb") as f:
                    f.write(donnees)
                message = "Enregistrée dans Pictures/MesPhotos"
                Scanner.scanFile(PythonActivity.mActivity, [chemin], None, None)
            except PermissionError:
                chemin = os.path.join(self.user_data_dir, f"photo_{int(time.time())}{extension}")
                with open(chemin, "wb") as f:
                    f.write(donnees)
                message = "Accès refusé : photo gardée dans le dossier de l'application"
        except Exception as erreur:
            message = f"Erreur : {erreur}"
        self.terminer(message)

    def terminer(self, message):
        def maj(dt):
            self.root.ids.bouton.disabled = False
            self.statut(message)
        Clock.schedule_once(maj)

    def statut(self, message):
        self.root.ids.statut.text = message


if __name__ == "__main__":
    NavigateurApp().run()
    
