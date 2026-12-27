package io.pine.dive;

import java.math.BigDecimal;

/** A cursor advances only on a re-observed expression. No taps are queued. */
final class Flight {
    enum Step { WAIT, HINT, PRESS, DONE, STOP }
    final String formula;
    final boolean guide;
    private int cursor;
    private long deadline;
    private boolean pending, ready;
    private int emptyReads;
    String reason="";
    Flight(String value,boolean guide){this.formula=value;this.guide=guide;}
    int index(){return cursor;}
    char key(){return cursor<formula.length()?formula.charAt(cursor):'=';}
    String prefix(){return formula.substring(0,Math.min(formula.length(),cursor));}
    static String norm(String input){
        return input==null?"":input.replaceAll("[\\s,\\u00a0\\u2009\\u202f\\u200e\\u200f]","")
                .replace("−","-").replace("﹣","-").replace("＊","×").replace("*","×").replace("x","×")
                .replace("/","÷").replace("＝","=").replace("＋","+");
    }
    Step stop(String why){reason=why;return Step.STOP;}
    private boolean correct(String display){
        try{
            BigDecimal actual=new BigDecimal(display), expected=Plan.evaluate(formula);
            return actual.subtract(expected).abs().compareTo(new BigDecimal("0.000001"))<=0;
        }catch(Exception e){return false;}
    }
    // Called on the phone UI thread, with visible, current digits only.
    Step observe(String raw,String result,boolean equalsClicked,long now){
        String text=norm(raw);
        if(!ready){
            String leftover=norm(result);
            if((!text.isEmpty()&&!text.equals("0"))||(!leftover.isEmpty()&&!leftover.matches("0(?:[.]0+)?")))
                return stop("计算器有旧内容，请自行清空后重试");
            ready=true;
        }
        if(cursor==formula.length()&&(pending||equalsClicked)){
            String answer=norm(result);
            if((!text.equals(formula)&&correct(text))||(text.isEmpty()&&correct(answer))||
               (equalsClicked&&correct(answer))){cursor++;return Step.DONE;}
            if(!text.isEmpty()&&!text.equals(formula)&&!correct(text))return stop("计算器显示不同，已交还控制");
            if(!pending){pending=true;deadline=now+2300;}
        }
        if(cursor<formula.length()&&text.equals(formula.substring(0,cursor+1))&&(pending||guide)){
            cursor++;pending=false;emptyReads=0;return Step.WAIT;
        }
        if(!text.equals(prefix())&&!(cursor==0&&text.equals("0"))){
            if(pending&&text.isEmpty()&&emptyReads++<3)return Step.WAIT;
            return stop("发现其他输入，已停止");
        }
        if(pending)return now<deadline?Step.WAIT:stop("没有读到按键结果，已停止");
        if(guide)return Step.HINT;
        deadline=now+2300;pending=true;return Step.PRESS;
    }
}
