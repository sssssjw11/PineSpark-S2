package io.pine.dive;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.security.cert.X509Certificate;
import java.util.*;
import javax.net.ssl.*;

/** Exactly one short-lived QR, one connection, no persistent trust or background daemon. */
final class Link implements Closeable, Runnable {
    interface Host {
        void code(String qr);
        void connected();
        String exchange(String request) throws Exception;
        void ended(String why);
    }
    interface Identity { KeyStore load() throws Exception; }
    private final Host host;
    private final Identity identity;
    private final char[] password;
    private final String address;
    private volatile boolean closed;
    private volatile SSLServerSocket server;
    private volatile Socket current;
    Link(Host host,Identity identity,char[] password,String address){
        this.host=host;this.identity=identity;this.password=password;this.address=address;
    }
    static String localIp() throws IOException {
        String backup=null;
        for(NetworkInterface n:Collections.list(NetworkInterface.getNetworkInterfaces())){
            if(!n.isUp()||n.isLoopback())continue;
            for(InetAddress a:Collections.list(n.getInetAddresses())){
                if(!(a instanceof Inet4Address)||!a.isSiteLocalAddress())continue;
                if(n.getName().matches("(wlan|wifi|ap|swlan).*"))return a.getHostAddress();
                if(n.getName().startsWith("eth"))backup=a.getHostAddress();
            }
        }
        if(backup==null)throw new IOException("wifi");
        return backup;
    }
    static String token(byte[] bytes){return Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);}
    static String read(InputStream in)throws IOException{
        ByteArrayOutputStream out=new ByteArrayOutputStream();
        for(int i=0;i<2048;i++){
            int b=in.read();
            if(b<0)throw new EOFException();
            if(b==10)return new String(out.toByteArray(),StandardCharsets.UTF_8);
            out.write(b);
        }
        throw new IOException("line");
    }
    static void write(OutputStream out,String line)throws IOException{
        out.write((line+"\n").getBytes(StandardCharsets.UTF_8));out.flush();
    }
    private static SSLContext context(KeyStore ks,char[] password)throws Exception{
        KeyManagerFactory f=KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm());
        f.init(ks,password);
        SSLContext ctx=SSLContext.getInstance("TLS");ctx.init(f.getKeyManagers(),null,new SecureRandom());
        return ctx;
    }
    @Override public void run(){
        boolean paired=false;
        String end="配对码已过期，请重新连接";
        try{
            String ip=address==null?localIp():address;
            KeyStore ks=identity.load();
            X509Certificate cert=(X509Certificate)ks.getCertificate("pine");
            String digest=token(MessageDigest.getInstance("SHA-256").digest(cert.getEncoded()));
            byte[] secret=new byte[24];new SecureRandom().nextBytes(secret);
            byte[] permit=token(secret).getBytes(StandardCharsets.US_ASCII);
            try(SSLServerSocket ss=(SSLServerSocket)context(ks,password).getServerSocketFactory()
                    .createServerSocket(0,1,InetAddress.getByName(ip))){
                server=ss;if(closed)return;
                ss.setSoTimeout(1000);
                host.code("PD1|"+ip+"|"+ss.getLocalPort()+"|"+digest+"|"+token(secret));
                long deadline=System.nanoTime()+120_000_000_000L;
                while(!closed&&System.nanoTime()<deadline){
                    try(SSLSocket s=(SSLSocket)ss.accept()){
                        current=s;if(closed)return;
                        s.setSoTimeout(2900);s.setTcpNoDelay(true);
                        s.startHandshake();
                        InputStream in=new BufferedInputStream(s.getInputStream());
                        OutputStream out=s.getOutputStream();
                        String presented=read(in);
                        if(System.nanoTime()>deadline||!MessageDigest.isEqual(permit,presented.getBytes(StandardCharsets.UTF_8)))continue;
                        paired=true;ss.close();host.connected();write(out,"OK");
                        long until=System.nanoTime()+1_800_000_000_000L;
                        while(!closed&&System.nanoTime()<until){
                            String response=host.exchange(read(in));
                            if(closed)return;
                            write(out,response);
                        }
                        end="本次配对已结束";return;
                    }catch(IOException e){if(paired)throw e;}
                    finally{current=null;}
                }
            }
        }catch(Exception e){
            end=paired?"松果已断开，任务已停止":"wifi".equals(e.getMessage())?"请连接同一个 Wi-Fi 再试":"无法启动配对，请检查网络和系统密钥服务";
        }finally{close();host.ended(end);}
    }
    @Override public void close(){
        closed=true;
        try{if(server!=null)server.close();}catch(Exception ignored){}
        try{if(current!=null)current.close();}catch(Exception ignored){}
    }
}
