#!/usr/bin/env bash
# Requirements: preserve the sealed R12-C package transaction and candidate list.
# Unknowns: APT rolling availability and Docker build layer export/storage costs.
# Follow-up: share this installer with development CI only after separate approval.
# Optimization: keep APT download and cleanup in one image layer.
# Risks/verification: no credentials, foreign sources or host binfmt registration;
# actual BuildKit install and downstream build still require runtime acceptance.
export DEBIAN_FRONTEND=noninteractive DEBCONF_NONINTERACTIVE_SEEN=true
export APT_LISTCHANGES_FRONTEND=none NEEDRESTART_MODE=a
export FORCE_UNSAFE_CONFIGURE=1 TZ=Etc/UTC LANG=C.UTF-8 LC_ALL=C.UTF-8
set -euo pipefail
apt-get -o APT::Update::Error-Mode=any update; \
apt-get install -y --no-install-recommends \
    bash sudo coreutils findutils diffutils util-linux procps file \
    ca-certificates curl wget git git-lfs gnupg jq rsync openssh-client tar \
    gzip bzip2 xz-utils zstd zip unzip patch build-essential binutils bc \
    bison flex gawk autoconf automake libtool pkgconf cmake ninja-build \
    python3 python3-pip python3-venv perl libssl-dev libelf-dev \
    libncurses-dev zlib1g-dev tmux iproute2 iputils-ping docker.io \
    docker-buildx gcc g++ genisoimage make \
    gcc-aarch64-linux-gnu g++-aarch64-linux-gnu binutils-aarch64-linux-gnu \
    libc6-dev-arm64-cross gcc-arm-linux-gnueabihf g++-arm-linux-gnueabihf \
    binutils-arm-linux-gnueabihf libc6-dev-armhf-cross gcc-riscv64-linux-gnu \
    g++-riscv64-linux-gnu binutils-riscv64-linux-gnu libc6-dev-riscv64-cross \
    gcc-arm-none-eabi binutils-arm-none-eabi gcc-mingw-w64 g++-mingw-w64 \
    binutils-mingw-w64 \
    kmod pahole u-boot-tools libfdt-dev libbpf-dev libcap-dev libdw-dev libzstd-dev \
    python3-dev; \
optional_packages="7zip ack antlr3 asciidoc autopoint clang clangd cpio device-tree-compiler \
    dwarves ecj fastjar gperf haveged help2man intltool libglib2.0-dev \
    libgmp-dev libltdl-dev libmpc-dev libmpfr-dev libreadline-dev libxml2 \
    libxml2-utils lld lldb lz4 lzop python3-setuptools python3-socks \
    python3-unidecode re2c schedtool scons squashfs-tools subversion swig \
    uglifyjs vim xsltproc \
    gfortran gdb gdb-multiarch llvm llvm-dev clang-format clang-tidy libc++-dev \
    libc++abi-dev gcc-arm-linux-gnueabi g++-arm-linux-gnueabi \
    binutils-arm-linux-gnueabi libc6-dev-armel-cross gcc-mips-linux-gnu \
    g++-mips-linux-gnu binutils-mips-linux-gnu libc6-dev-mips-cross \
    gcc-mipsel-linux-gnu g++-mipsel-linux-gnu binutils-mipsel-linux-gnu \
    libc6-dev-mipsel-cross gcc-mips64el-linux-gnuabi64 g++-mips64el-linux-gnuabi64 \
    binutils-mips64el-linux-gnuabi64 libc6-dev-mips64el-cross gcc-powerpc-linux-gnu \
    g++-powerpc-linux-gnu binutils-powerpc-linux-gnu libc6-dev-powerpc-cross \
    gcc-powerpc64le-linux-gnu g++-powerpc64le-linux-gnu \
    binutils-powerpc64le-linux-gnu libc6-dev-ppc64el-cross libnewlib-arm-none-eabi \
    ccache sccache distcc \
    coccinelle pigz global dfu-util python3-libfdt efitools sbsigntool pesign \
    gnu-efi libefivar-dev bpftool libcap-ng-dev libudev-dev libmount-dev \
    libblkid-dev libpython3-dev python3-asteval python3-coverage python3-filelock \
    python3-pkg-resources python3-pycryptodome python3-pyelftools python3-pytest \
    python3-pytest-xdist python3-subunit python3-testtools libgnutls28-dev \
    libsdl2-dev graphviz imagemagick uuid-dev python3-sphinx \
    python3-sphinx-rtd-theme python3-sphinxcontrib.apidoc doxygen universal-ctags \
    gdisk lzma-alone liblzma-dev libguestfs-tools rustc cargo bindgen libclang-dev \
    rust-src \
    default-jdk ant ant-optional maven gradle \
    repo adb fastboot android-sdk-libsparse-utils android-sdk-ext4-utils abootimg img2simg \
    x11proto-dev libx11-dev libxext-dev libxrender-dev libxi-dev libxtst-dev \
    libgl-dev libgl1-mesa-dev libegl-dev fontconfig libfontconfig1-dev libfreetype-dev \
    libpng-dev libjpeg-dev flex-old tofrodos dos2unix pngcrush xmlto texinfo xxd \
    golang-go python3-mako python3-markdown python3-networkx python3-protobuf \
    python3-yaml python3-requests protobuf-compiler libprotobuf-dev liblz4-dev \
    libbz2-dev libbrotli-dev libc6-i386 lib32stdc++6 lib32gcc-s1 \
    libarchive-tools libarchive-dev fakeroot debhelper devscripts equivs \
    lvm2 dmsetup parted fdisk e2fsprogs dosfstools f2fs-tools btrfs-progs xfsprogs \
    erofs-utils mtd-utils mtools cryptsetup xorriso debootstrap mmdebstrap \
    fakechroot proot qemu-user qemu-user-static qemu-system-x86 qemu-system-arm \
    qemu-utils binfmt-support systemd-container \
    libffi-dev libxml2-dev libxslt1-dev \
    nasm yasm glslang-tools frei0r-plugins-dev frei0r-plugins ladspa-sdk liblilv-dev spirv-headers \
    libaom-dev libdav1d-dev libjxl-dev libopenjp2-7-dev librav1e-dev libsvtav1enc-dev libtheora-dev \
    libwebp-dev libx264-dev libx265-dev libvpx-dev libxvidcore-dev \
    flite1-dev libbs2b-dev libcdio-paranoia-dev libchromaprint-dev libcodec2-dev libgme-dev \
    libgsm1-dev libjack-jackd2-dev libmp3lame-dev libmysofa-dev libopenal-dev libopencore-amrnb-dev \
    libopencore-amrwb-dev libopenmpt-dev libopus-dev libpulse-dev librubberband-dev libshine-dev \
    libsoxr-dev libspeex-dev libtwolame-dev libvo-amrwbenc-dev libvorbis-dev libasound2-dev \
    libaribb24-dev libass-dev libfontconfig-dev libfribidi-dev libharfbuzz-dev librsvg2-dev \
    libxcb-shape0-dev libxcb-shm0-dev libxcb-xfixes0-dev libxv-dev libzimg-dev libzvbi-dev \
    libvidstab-dev \
    libdrm-dev libffmpeg-nvenc-dev libplacebo-dev libva-dev libvdpau-dev libvpl-dev libvulkan-dev \
    ocl-icd-opencl-dev libshaderc-dev \
    libbluray-dev libdvdnav-dev libdvdread-dev libdc1394-dev libiec61883-dev libavc1394-dev \
    librabbitmq-dev librist-dev libsctp-dev libsmbclient-dev libsnappy-dev libsrt-gnutls-dev \
    libssh-dev libtesseract-dev libzmq3-dev \
    libavcodec-dev libavdevice-dev libavfilter-dev libavformat-dev libavutil-dev libswresample-dev \
    libswscale-dev \
    dash psmisc acl attr locales debianutils aria2 dnsutils bind9-dnsutils netcat-openbsd mercurial patchutils \
    quilt pbzip2 libtool-bin meson gettext ruby ruby-dev nodejs npm asciidoctor time strace ltrace \
    parallel moreutils pv docker-compose-v2 gh yq openssl dpkg-dev reprepro aptly \
    libvmaf-dev libopenh264-dev libfdk-aac-dev liblcms2-dev liblc3-dev libkvazaar-dev"; \
candidates="$(LC_ALL=C apt-cache policy $optional_packages)"; \
available_packages="$(printf '%s\n' "$candidates" | awk -v requested="$optional_packages" ' \
    /^[^[:space:]]+:/ { package = $1; sub(/:$/, "", package) } \
    $1 == "Candidate:" && $2 != "(none)" { available[package] = 1 } \
    END { \
      count = split(requested, packages); \
      for (i = 1; i <= count; i++) { \
        if (packages[i] in available) printf "%s ", packages[i]; \
        else printf "No APT candidate for %s\n", packages[i] > "/dev/stderr"; \
      } \
    }')"; \
if [ -n "$available_packages" ]; then \
    apt-get install -y --no-install-recommends --no-remove $available_packages; \
fi; \
ln -sf /usr/bin/python3 /usr/bin/python; \
apt-get clean; \
rm -rf /var/lib/apt/lists/*
