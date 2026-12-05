const backend = process.env.UPTAKE_BACKEND_ORIGIN ?? "http://127.0.0.1:8000";

const nextConfig = {
  async rewrites() {
    return [{ source: "/api/intake/:path*", destination: `${backend}/api/intake/:path*` }];
  },
  experimental: {
    // Keep build-time type checking in process when worker stdout is unavailable.
    useTypeScriptCli: false,
  },
};

export default nextConfig;
