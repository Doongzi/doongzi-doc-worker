## 실행 순서 (운영용)                                                            
                                                                              
### 1. nvidia-container-toolkit 설치 (호스트, 최초 1회)                                                                                                        
```                                                                             
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg         
  
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list              
                  
sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker                                                 
```
                                                                                
### 2. .tailscale설치로그인 및 env.local 파일 작성                                                       
```
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up   
```

### 3. Docker 이미지 빌드
```                                                                            
docker build -t ocr-worker:latest .                       
```

### 4. Worker 실행                                            
```
docker compose up -d
```

- 전제 조건
  - NVIDIA GPU + 드라이버 설치된 상태                                           
  - ~/.paddlex, ~/.cache/datalab 에 모델 가중치 존재
  - Redis, S3, PostgreSQL 접근 가능한 상태                                      
                                               


---
## 테스트 실행순서(run_pipeline.py)

### 1. nvidia-container-toolkit 설치 (호스트, 최초 1회)                           
```                                                                             
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg         
  
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list              
                  
sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker                                                 
```

### 2. Docker 이미지 빌드                                                         
```                  
cd /path/to/doongzi-doc-worker/ocr-worker docker build -t ocr-worker:latest .                                           
```  
### 3. 파이프라인 실행                                                            
```                  
docker run --rm --gpus all \                                                  
-v "/path/to/pdf_dir:/data:ro" \
-v "${HOME}/.paddlex:/root/.paddlex:ro" \                                   
-v "${HOME}/.cache/datalab:/root/.cache/datalab:ro" \                       
-v "/path/to/ocr-worker/json_structure:/app/json_structure" \               
ocr-worker:latest \                                                         
python3 /app/run_pipeline.py \                                              
--pdf-path "/data/파일명.pdf"                                               
```                                                                                

- 결과 JSON은 ocr-worker/json_structure/ 에 저장됩니다.                         
                                                                                
                                                                        
- 전제 조건       
    - NVIDIA GPU + 드라이버 설치된 상태                                           
    - ~/.paddlex, ~/.cache/datalab 에 모델 가중치 존재 (없으면 첫 실행 시 자동 다운로드 함) 