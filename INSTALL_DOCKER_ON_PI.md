# Remove old/conflicting packages (ok if none are installed)
```
sudo apt remove -y docker.io docker-compose docker-doc podman-docker containerd runc
```

# Install ca cert and include docker keyrings
```
sudo apt update
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/debian $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
| sudo tee /etc/apt/sources.list.d/docker.list
```

# Install docker and docker-compose
```
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

sudo usermod -aG docker $USER
sudo systemctl enable --now docker containerd   # usually already enabled
# log out/in SSH/SHELL
# OR use command: newgrp docker)
docker run --rm hello-world
docker compose version
```