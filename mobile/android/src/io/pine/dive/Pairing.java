package io.pine.dive;

import android.graphics.Bitmap;
import android.security.keystore.*;
import java.math.BigInteger;
import java.security.*;
import java.util.Date;
import javax.security.auth.x500.X500Principal;
import io.nayuki.qrcodegen.QrCode;

final class Pairing {
    static synchronized KeyStore tls() throws Exception{
        KeyStore ks=KeyStore.getInstance("AndroidKeyStore");ks.load(null);
        if(!ks.containsAlias("pine")){
            KeyPairGenerator gen=KeyPairGenerator.getInstance("RSA","AndroidKeyStore");
            gen.initialize(new KeyGenParameterSpec.Builder("pine",KeyProperties.PURPOSE_SIGN|KeyProperties.PURPOSE_VERIFY)
                .setSignaturePaddings(KeyProperties.SIGNATURE_PADDING_RSA_PKCS1,KeyProperties.SIGNATURE_PADDING_RSA_PSS)
                .setDigests(KeyProperties.DIGEST_SHA256,KeyProperties.DIGEST_SHA384,KeyProperties.DIGEST_SHA512)
                .setCertificateSerialNumber(BigInteger.ONE).setKeySize(2048)
                .setCertificateSubject(new X500Principal("CN=PineDive"))
                .setCertificateNotBefore(new Date(946684800000L))
                .setCertificateNotAfter(new Date(4102444800000L)).build());
            gen.generateKeyPair();ks.load(null);
        }
        return ks;
    }
    static Bitmap render(String text){
        QrCode qr=QrCode.encodeText(text,QrCode.Ecc.MEDIUM);
        int size=(qr.size+8)*10;
        Bitmap bmp=Bitmap.createBitmap(size,size,Bitmap.Config.RGB_565);
        int[] row=new int[size];
        for(int y=0;y<size;y++){
            for(int x=0;x<size;x++)row[x]=qr.getModule(x/10-4,y/10-4)?0xff10201c:0xffffffff;
            bmp.setPixels(row,0,size,0,y,size,1);
        }
        return bmp;
    }
}
