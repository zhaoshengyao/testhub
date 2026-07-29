# TestHub local deployment diagnosis

## Environment check
- Python currently running: 3.11.15
- Node.js: v24.15.0
- Redis: redis-server v=3.0.504 available
- MySQL client: not found in PATH

## Risk notes
- Project README expects Python 3.12
- Uses Django 4.2 + DRF with MySQL backend
- Redis/Celery are required for async tasks
- Frontend entry: `frontend` directory with Vue 3 + Vite

## Deployment plan
1) Create venv with project Python and install requirements
2) Prepare `.env` manually since `.env.example` exists
3) Ensure MySQL is installed and running locally
4) Run migrations and start backend
5) Install frontend deps and start dev server
