# ===================================================================
# 文件：frontend/Dockerfile（前端容器构建脚本）
# 用途：将模块化临床工作台（HTML/CSS/ES Modules）打入轻量 nginx 镜像，内网零 CDN 依赖
# ===================================================================

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html styles.css api.js app.js /usr/share/nginx/html/
EXPOSE 80
