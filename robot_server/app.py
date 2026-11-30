from flask import Flask
from routes.chat import chat_bp

app = Flask(__name__)

app.register_blueprint(chat_bp)

@app.route("/")
def home():
    return "Companion Robot Backend Running"

@app.route("/health")
def health():
    return {"status": "online"}

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=5000,
        debug=True
    )