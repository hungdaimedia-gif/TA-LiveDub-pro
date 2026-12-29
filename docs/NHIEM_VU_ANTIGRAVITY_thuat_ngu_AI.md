# Nhiệm vụ cho Antigravity: thuật ngữ AI / học máy / thuật toán cho HDS-Play

Làm **2 file**, chỉ THÊM dòng (không xoá, không sửa code):
- `G:\hdsplay\Hds-Player\data\thuat_ngu.txt` — model dịch dùng: `nguồn = bản dịch`
- `G:\hdsplay\Hds-Player\data\phat_am.txt` — giọng đọc dùng: `từ = cách đọc` (cho những từ GIỮ NGUYÊN tiếng Anh)

## Nguyên tắc dịch (thuat_ngu.txt)
Chọn 1 trong 3 cách, theo cách giới làm AI ở Việt Nam hay nói:
1. **Dịch hẳn** khi tiếng Việt đã quen: `machine learning = học máy`, `neural network = mạng nơ-ron`, `dataset = tập dữ liệu`
2. **Dịch + giữ gốc trong ngoặc** khi người nghe cần biết từ gốc: `overfitting = quá khớp (overfitting)`,
   `fine-tuning = tinh chỉnh (fine-tuning)`, `embedding = vector nhúng (embedding)`
3. **Giữ nguyên** khi dân trong nghề chỉ nói tiếng Anh: `transformer = transformer`, `token = token`,
   `prompt = prompt`, `LoRA = LoRA`, `GPU = GPU` → và THÊM cách đọc vào phat_am.txt nếu chưa có.
- Viết thường (trừ tên riêng / viết tắt). Mỗi thuật ngữ thêm cả dạng số nhiều nếu hay gặp (`model`, `models`).
- Chữ Hán tương ứng hay gặp trong video Trung Quốc thì thêm dòng riêng: `大模型 = mô hình lớn`, `算力 = sức mạnh tính toán`,
  `深度学习 = học sâu`, `提示词 = prompt`.

## Nguyên tắc đọc (phat_am.txt) — giữ đúng luật đã dùng
Chỉ âm tiết tiếng Việt hợp lệ; phụ âm cuối chỉ `c ch m n ng nh p t`; cụm phụ âm đầu tách bằng "ờ";
viết tắt đọc từng chữ cái (A ây, B bi, C xi, D đi, E i, F ép, G gi, H ếch, I ai, J giây, K cây, L eo, M em, N en,
O ô, P pi, Q kiu, R a, S ét, T ti, U iu, V vi, W đáp bờ liu, X ích, Y oai, Z dét). Kiểm tra bằng `scripts\vncheck.py`.

## Danh sách cần làm (gợi ý — bổ sung thêm cho đủ ~1.000–1.500 dòng)

### 1. Nền tảng AI / học máy
artificial intelligence, AI, AGI, ASI, machine learning, deep learning, neural network, deep neural network, model,
algorithm, training, inference, dataset, training set, validation set, test set, label, labeled data, feature, parameter,
hyperparameter, weight, bias, loss, loss function, cost function, objective, accuracy, precision, recall, F1 score,
overfitting, underfitting, generalization, regularization, dropout, batch, batch size, epoch, iteration, learning rate,
gradient, gradient descent, stochastic gradient descent, SGD, Adam, optimizer, backpropagation, activation function,
ReLU, sigmoid, softmax, tanh, normalization, batch normalization, layer normalization, layer, hidden layer, neuron,
perceptron, supervised learning, unsupervised learning, semi-supervised, self-supervised, reinforcement learning, RL,
reward, policy, agent, environment, Q-learning, clustering, classification, regression, prediction, anomaly detection,
dimensionality reduction, PCA, k-means, k-nearest neighbors, KNN, decision tree, random forest, gradient boosting,
XGBoost, support vector machine, SVM, naive Bayes, linear regression, logistic regression, cross-validation, benchmark,
baseline, ablation, state of the art, SOTA, scaling law, emergent ability

### 2. Kiến trúc mạng & mô hình
CNN, convolution, kernel, pooling, RNN, LSTM, GRU, transformer, attention, self-attention, multi-head attention,
encoder, decoder, encoder-decoder, autoencoder, VAE, GAN, generator, discriminator, diffusion model, latent space,
latent diffusion, U-Net, ViT, vision transformer, CLIP, mixture of experts, MoE, residual connection, skip connection,
positional encoding, RoPE, embedding, word embedding, vector, tensor, matrix, logits, sampling, temperature, top-k, top-p,
beam search, greedy decoding

### 3. Mô hình ngôn ngữ lớn (LLM)
large language model, LLM, small language model, SLM, foundation model, base model, pretrained model, pretraining,
fine-tuning, instruction tuning, RLHF, DPO, alignment, chatbot, assistant, prompt, prompt engineering, system prompt,
zero-shot, few-shot, one-shot, chain of thought, CoT, reasoning, reasoning model, thinking, context window, context length,
token, tokenizer, tokenization, hallucination, grounding, RAG, retrieval, vector database, semantic search, knowledge base,
agent, AI agent, agentic, tool use, function calling, MCP, multi-agent, orchestration, memory, long-term memory,
open-weight, open source, closed source, API, API key, rate limit, latency, throughput, quantization, int8, int4, 4-bit,
GGUF, distillation, knowledge distillation, LoRA, QLoRA, PEFT, checkpoint, weights, parameters, 7B, 70B, benchmark,
MMLU, leaderboard, jailbreak, guardrails, safety, red teaming

### 4. AI tạo ảnh / video / âm thanh
generative AI, GenAI, text-to-image, image-to-image, text-to-video, image-to-video, video-to-video, text-to-speech, TTS,
speech-to-text, STT, ASR, voice cloning, lip sync, upscale, upscaling, super resolution, inpainting, outpainting,
denoising, sampler, scheduler, steps, CFG scale, guidance scale, seed, negative prompt, ControlNet, IP-Adapter,
reference image, character consistency, style transfer, motion, camera motion, keyframe, frame interpolation,
4K, resolution, aspect ratio, render, rendering, workflow, node, pipeline, checkpoint, VAE, LoRA training, dataset tagging

### 5. Phần cứng & hạ tầng
GPU, CPU, TPU, NPU, VRAM, RAM, CUDA, tensor core, FLOPS, TFLOPS, compute, data center, cluster, cloud, on-premise,
edge AI, on-device, inference server, serving, deployment, scaling, distributed training, parallelism, bandwidth,
memory bandwidth, HBM, PCIe, NVLink

### 6. Thuật toán & lập trình hay gặp trong video AI
algorithm, data structure, array, list, hash table, graph, tree, binary search, sorting, recursion, complexity, Big O,
optimization, heuristic, search, brute force, dynamic programming, greedy algorithm, Monte Carlo, Markov chain,
probability, statistics, distribution, mean, variance, standard deviation, linear algebra, calculus, derivative,
matrix multiplication, dot product, cosine similarity, Python, PyTorch, TensorFlow, JAX, NumPy, pandas, scikit-learn,
Jupyter notebook, Colab, Hugging Face, Kaggle, GitHub, repository, open source library, framework, SDK, script

### 7. Chữ Hán hay gặp trong video AI Trung Quốc (thêm dòng chữ Hán → tiếng Việt)
人工智能, 机器学习, 深度学习, 神经网络, 大模型, 大语言模型, 模型, 算法, 算力, 训练, 推理, 数据集, 参数, 微调,
提示词, 智能体, 多模态, 生成式, 文生图, 图生图, 文生视频, 图生视频, 开源, 闭源, 显卡, 显存, 本地部署, 量化, 蒸馏,
知识库, 向量数据库, 幻觉, 对齐, 强化学习, 工作流, 节点, 插件, 一键生成, 提示词工程

## Ví dụ mẫu
```
# thuat_ngu.txt
machine learning = học máy
deep learning = học sâu
neural network = mạng nơ-ron
overfitting = quá khớp (overfitting)
fine-tuning = tinh chỉnh (fine-tuning)
transformer = transformer
hallucination = ảo giác (hallucination)
大模型 = mô hình lớn
算力 = sức mạnh tính toán
智能体 = AI agent

# phat_am.txt (chỉ cho từ giữ nguyên tiếng Anh)
transformer = tran pho mơ
overfitting = âu vơ phít tinh
fine-tuning = phai tiu ninh
hallucination = hơ lu xi nây sần
```

## Kiểm tra trước khi báo xong
```
cd G:\hdsplay\Hds-Player\app
.venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'scripts'); from vncheck import reading_ok; bad=[l for l in open(r'..\data\phat_am.txt',encoding='utf-8') if '=' in l and not l.startswith('#') and reading_ok(l.split('=',1)[1])]; print('phat_am sai:', bad)"
.venv\Scripts\python.exe -c "from talivedub.guide import GLOSSARY; from pathlib import Path; GLOSSARY.setup(Path(r'..\data')); print(len(GLOSSARY.items)); print(GLOSSARY.match(['We use fine-tuning to fix overfitting', '大模型需要算力']))"
```
Không được có dòng trùng nguồn với bản dịch khác nhau. Gửi lại: số dòng thêm vào mỗi file + 20 ví dụ.
