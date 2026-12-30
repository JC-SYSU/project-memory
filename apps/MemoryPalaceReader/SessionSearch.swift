import Foundation
import SQLite3

struct MessageHit:Identifiable {
    struct ID:Hashable {let session:TitleKey, ordinal:Int}
    let id:ID, body:String, mine:Bool, time:Double
    // Keep the original spelling in previews, including full-width letters.
    func preview(_ query:String)->[(String,Bool)] {
        let terms=query.split(whereSeparator:\.isWhitespace).map(String.init)
        let options:String.CompareOptions=[.caseInsensitive,.widthInsensitive]
        func pieces(_ text:String,_ terms:[String])->[(String,Bool)]? {
            let first=terms.compactMap{text.range(of:$0,options:options)}.min{$0.lowerBound<$1.lowerBound}
            guard let first else{return nil}
            let begin=text.index(first.lowerBound,offsetBy:-14,limitedBy:text.startIndex) ?? text.startIndex
            let end=text.index(first.upperBound,offsetBy:80,limitedBy:text.endIndex) ?? text.endIndex
            let snippet=String(text[begin..<end]).replacingOccurrences(of:"\n",with:" ")
            var spans:[Range<String.Index>]=[]
            for term in terms {
                var from=snippet.startIndex
                while from<snippet.endIndex,let range=snippet.range(of:term,options:options,range:from..<snippet.endIndex),!range.isEmpty{
                    spans.append(range);from=range.upperBound
                }
            }
            var result:[(String,Bool)]=[],cursor=snippet.startIndex
            if begin != text.startIndex {result.append(("…",false))}
            var merged:[Range<String.Index>]=[]
            for span in spans.sorted(by:{$0.lowerBound<$1.lowerBound}){
                if let last=merged.last,last.upperBound>=span.lowerBound{
                    merged[merged.count-1]=last.lowerBound..<max(last.upperBound,span.upperBound)
                }else{merged.append(span)}
            }
            for span in merged{
                result.append((String(snippet[cursor..<span.lowerBound]),false))
                result.append((String(snippet[span]),true));cursor=span.upperBound
            }
            result.append((String(snippet[cursor...])+(end==text.endIndex ? "":"…"),false))
            return result
        }
        return pieces(body,terms) ?? pieces(SessionSearch.normalized(body),terms.map(SessionSearch.normalized)) ?? [(String(body.prefix(95)),false)]
    }
}

actor SessionSearch {
    private struct Line {let ordinal:Int, body:String, folded:Data, mine:Bool, time:Double}
    private struct Document {let revision:Int64, lines:[Line]}
    private var documents:[TitleKey:Document]=[:]
    private let file:String
    init(file:String = (ProcessInfo.processInfo.environment["HOME"] ?? NSHomeDirectory())+"/Library/Caches/local.memorypalace.reader/snapshot-v1.sqlite"){
        self.file=file
    }
    fileprivate static func normalized(_ s:String)->String {
        s.precomposedStringWithCompatibilityMapping.folding(options:.caseInsensitive,locale:Locale(identifier:"en_US_POSIX"))
    }
    func find(_ query:String)throws->[MessageHit] {
        let words=Set(query.split(whereSeparator: \.isWhitespace).map{Data(Self.normalized(String($0)).utf8)})
        guard !words.isEmpty else{return []}
        let db=try TitleDB(file)
        try db.rows("BEGIN"){_ in}
        var catalog:[(TitleKey,Int64,String)]=[]
        try db.rows("""
            SELECT s.path,s.id,s.client,b.revision,b.palace_title
            FROM catalogue_session s JOIN bodies b USING(path,id,client)
            WHERE s.available=1
            """){s in
            catalog.append((TitleKey(path:TitleDB.str(s,0),id:TitleDB.str(s,1),client:TitleDB.str(s,2)),sqlite3_column_int64(s,3),TitleDB.str(s,4)))
        }
        let visible=Set(catalog.map{$0.0})
        documents=documents.filter{visible.contains($0.key)}
        var hits:[MessageHit]=[]
        for (key,revision,summary) in catalog {
            try Task.checkCancellation()
            if documents[key]?.revision != revision {
                var lines:[Line]=[]
                try db.rows("SELECT ord,body,user,time FROM messages WHERE path=? AND id=? AND client=?",[key.path,key.id,key.client]){s in
                    guard !Task.isCancelled else{return}
                    let body=TitleDB.str(s,1)
                    lines.append(Line(ordinal:Int(sqlite3_column_int64(s,0)),body:body,folded:Data(Self.normalized(body).utf8),mine:sqlite3_column_int(s,2) != 0,time:sqlite3_column_double(s,3)))
                }
                try Task.checkCancellation()
                documents[key]=Document(revision:revision,lines:lines)
            }
            let title=Data(Self.normalized(summary).utf8)
            var missing=words.filter{title.range(of:$0)==nil}
            let start=hits.count
            for line in documents[key]!.lines {
                var matched=false
                for word in words where line.folded.range(of:word) != nil {
                    matched=true;missing.remove(word)
                }
                if matched{hits.append(MessageHit(id:.init(session:key,ordinal:line.ordinal),body:line.body,mine:line.mine,time:line.time))}
            }
            if !missing.isEmpty{hits.removeSubrange(start...)}
        }
        hits.sort { a,b in
            if a.time != b.time{return a.time>b.time}
            let x=a.id.session,y=b.id.session
            if x==y{return a.id.ordinal>b.id.ordinal}
            return (x.path,x.id,x.client)<(y.path,y.id,y.client)
        }
        return hits
    }
}
