# Start from a small official Python image. Same version as your .venv.
FROM python:3.12-slim

# Print logs straight away instead of holding them in a buffer.
ENV PYTHONUNBUFFERED=1

# All our files go in /app inside the container.
WORKDIR /app

# Install packages first. Docker caches this step,
# so rebuilds are fast when only the code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the app code.
COPY . .

# The git commit this image was built from. deploy.py fills this in.
ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION

# Start the app. 0.0.0.0 means "accept connections from outside the container".
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]