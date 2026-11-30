import subprocess

model_path = "en_US-hfc_female-medium.onnx"
output_path = "output.wav"
text = "Hi there! Nice to meet you! I am your new robot assistant."

# Command to pipe text into piper
command = f'echo "{text}" | piper -m {model_path} -f {output_path}'
subprocess.run(command, shell=True)

print("Audio saved to output.wav")