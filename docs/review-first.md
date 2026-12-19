# 先審查，再由作者決定是否改稿

`review` 與 `build` 是不同操作：前者讀取既有稿件，輸出疑點與查核表；後者明確產生新草稿。審查不呼叫模型、不聯網、不寫回原稿、不自動接受修改。沒有發現問題不等於通過同行評審，也不保證刊登。

```sh
python -m papertrail review my-manuscript.docx --project my-research --out reviews
python -m papertrail review my-manuscript.md --project my-research \
  --protocol my-research/review-protocol.json \
  --claims my-research/claims.json --out reviews
```

輸出須在材料目錄之外，也不能包含原稿位置。每次建立新目錄，包含 `review.md`、機器可讀的 `review.json` 與 `claim-evidence.csv`。輸入雜湊記錄此次版本；`review.json` 的 `material_sha256` 對應材料。原稿不需要改成工具的格式。

現在也產生可離線直接開啟的 **`review.html`**，優先顯示匿名風險、需處理事項、核讀狀態及登記主張的來源關係。沒有外部腳本、字型或追蹤。數量不是品質分數，也不估計全稿查核覆蓋率；同一來源重複被引只計一個來源ID，不保證不同ID就是獨立證據。`decisions.csv` 為待作者填寫的決策表，不會自動採納或回寫修改。

## 專書寫作與印前檢核

確認為專書就啟用[專書排版流程](book.md)。撰寫與續章時同步核對證據，排製校樣後檢查本章，合稿時重驗全書。單純審查原稿仍為唯讀。書稿證據查核與印刷驗收各列結果，不能相互替代。

## 臺灣繁中學術潤飾（選用）

這一階段安排在主張、引文及證據界線查核之後。單說「稿證處理」仍是先審不改；只有作者明確指定「稿證處理，請潤飾」或授權修訂，才處理對應段落。不能因審查報告沒有提示，就推定稿件已通過查核。

1. **句子層：**參考 [kevintsai1202/Humanizer-zh-TW 的編輯規則](https://github.com/kevintsai1202/Humanizer-zh-TW/blob/main/SKILL.md)，刪除空話、重複與制式句型；保留作者立場、學術語氣、歸因、否定、條件、比較基準與結論的確定程度。原句清楚就不必改。
2. **用語層：**參考 [nagameTW/Formosa Humanizer 的臺灣用語與標點規則](https://github.com/nagameTW/formosa-humanizer/blob/main/SKILL.md)，複核作者正文中不合語境的用語、標點與翻譯腔。不全稿機械替換；原文引語、官方或歷史名稱、學科慣用術語、書目題名及期刊指定格式，不按通用對照表誤改。
3. **稿證複核：**逐段對照原稿與修訂副本；核對數字、單位、日期、版本、引文原字、註腳、DOI、頁碼、圖表指涉，以及主張與證據的連結。發現來源不明、可疑數字或推論超出證據時，只列待查，不替換來源、不補造事實。只看過書目或摘要，不標「已核原文」。文字修改若涉及論證或證據範圍，退回查核，由作者決定。
4. **交付：**保留原檔與既有清冊，另存可編輯 Word 副本與 Excel 或 CSV 證據清冊；標記改動位置、原句、建議句、理由與待查事項。未實際執行稿證程式時標「依稿證流程審查」，不標「程式驗證」。

可貼入支援讀取指令的專案或對話：

> 稿證處理，請潤飾。完成主張與證據核對後，只在指定範圍刪除冗詞、保留作者語氣，再檢查臺灣用語與中文標點。保留相關／因果、可能／確定、時間、歸因、數字與註腳的差別。查無來源就標待查。另存 Word 與證據清冊，不覆寫原件。

| 原句 | 可採的修訂 | 不可採的修訂 |
| --- | --- | --- |
| 這些結果在某種程度上顯示，兩者可能存在關聯。 | 結果顯示兩者可能相關。 | 結果證明甲導致乙。 |
| 主管機關表示，預計明年完成。 | 主管機關預計明年完成。 | 主管機關已完成。 |
| 官方文件原文稱「软件平台」。 | 正文可用「軟體平台」；原引語保留原字。 | 把引語中的「软件平台」直接換成「軟體平台」。 |

此處納入兩套技能的編輯分工與引用入口，不複製或安裝外部技能，不採其就地改檔模式，也不移除 AI 使用揭露或內容來源標記。Python `review` 仍是離線、只讀審查，不呼叫這兩套技能、不對外送稿。潤飾不等於原文查證、匿名審查或 AI 來源判定。

## 七項檢核與人工覆核

有了稿件與研究材料，可按[七項檢核的欄位說明](v11_schema_and_review.md)填寫[空白清冊](../templates/證據清冊_空白_v11.json)。把使用的版本、樣本數和頁段記在各主張所引用的來源下。同一篇研究可以支撐幾個不同主張，每處原文及使用方式都要分開查核。

| 選項 | 用途 |
|---|---|
| `--project` | 指定研究材料目錄，含 `project.json` 及研究筆記、書目卡或數據。 |
| `--protocol` 和 `--claims` | 可選。提供研究程序及主張對照資料，供既有審查功能使用。 |
| `--ledger` | 啟用七項檢核。清冊包含來源、主張、時序及版本。它與 `--claims` 採用不同格式。 |
| `--journal` | 可選。依刊名載入投稿規範，優先於專案內設定。 |

### 試跑圖書館活動範例

以下指令在儲存庫根目錄以 Bash 執行。正式審查時，原稿、清冊及研究資料請留在私人目錄，輸出另選不與材料重疊的位置。稿件與清冊各以 32 MiB 為限。請使用實際檔案及目錄，避免符號連結。

```sh
EX=examples/integrity-v11
RUN=$(python -m papertrail review "$EX/manuscript.md" \
  --project "$EX/native_project" --ledger "$EX/ledger.json" \
  --protocol "$EX/native_project/review-protocol.json" \
  --claims "$EX/native_project/claims.json" --out reviews)
echo "$RUN"
```

成功後，`workflow.json` 記下本次檔案的 SHA-256 與報告位置。兩次檢核讀取同一份暫存稿件，輸出前會比對原件並移除暫存輸入。若稿件或清冊有改動，請重跑審查。

| 位置 | 查閱重點 |
|---|---|
| `native/` 下的當次資料夾 | 在 `review.html` 查匿名風險、已登記的主張與文獻核讀狀態。原有的 `decisions.csv` 只對應這份審查。 |
| `integrity/` 下的當次資料夾 | `findings.csv` 列出七項檢核結果，`source-groups.csv` 和 `claim-evidence.csv` 可追查同源資料與主張。完整報告為 `integrity-review.json`。 |
| `handoff/` | 保存本次報告的逐位元副本、綁定檔及 26 欄人工決策表。每次執行都建立新的綁定碼。 |

範例中，主張 C05 引用正式版，填入的樣本數卻是預印本的 80 份，正式版清冊登錄為 120 份。程式會列出差異，接著要查明兩個數字是否對應相同的分析樣本。即使所有欄位一致，原文能否支持結論仍由審查人判讀。

### 回匯本次決策表

保留前 10 欄的原值，在後 16 欄記下實際核閱範圍、判定、頁段、理由及待查事項。若使用 Excel，請以文字格式匯入全部欄位，工作表命名為「人工決策」，欄名自 B5 至 AA5，資料從 B6 開始。日期填 `YYYY-MM-DD` 文字，避免公式及自動轉型。詳見[人工決策的 26 欄](v11_schema_and_review.md#人工決策的-26-欄)。

```sh
H="$RUN/handoff"
python -m papertrail reconcile validate \
  --report "$H/integrity-review-snapshot.json" \
  --manuscript "$EX/manuscript.md" --ledger "$EX/ledger.json" \
  --binding "$H/integrity-binding-v11.json" \
  --decisions "$H/integrity-decisions-v11.csv" --out "$RUN/check-01"
```

每次回匯要指定一個尚未建立的資料夾。上述命令以當次報告副本為準，也可以用 `workflow.json` 的 `integrity_review` 指向的原報告。回匯只比對選定的報告、原稿、證據清冊、綁定及決策表。研究程序、書目卡、期刊或其他材料有變更時，請重新執行完整審查。

| 結束碼 | 如何判讀 |
|---|---|
| `0` | 已建表，或既有覆核紀錄的必要欄位齊備。程式無法認證審查人或引文支持程度。 |
| `4` | 結構與版本相符，仍有人工待查事項。範例表尚未填寫，預期回傳此碼。 |
| `2` | 版本、問題編號或紀錄條件不符，或命令列參數有誤。 |
| `3` | 檔案、路徑或內容格式無法處理。 |

### 單獨檢核與示範文件

手上只有稿件與清冊時，可以單獨執行七項檢核。另建人工覆核表時，用 `prepare` 指定該次報告與同一批輸入。

```sh
DIR=$(python -m papertrail.integrity_review_v11 --manuscript "$EX/manuscript.md" \
  --ledger "$EX/ledger.json" --out reviews)
python -m papertrail reconcile prepare --report "$DIR/integrity-review.json" \
  --manuscript "$EX/manuscript.md" --ledger "$EX/ledger.json" --out "$DIR/handoff"
```

[示範資料夾](../examples/integrity-v11/demo)內的 Word 和 Excel 對應隨附的模擬報告與綁定檔。文件中提到的驗收紀錄屬於離線工具包。Word 可供列印討論，Excel 可用下列命令重現原有 48 列待查的結果。新跑的審查請使用新表。

```sh
D="$EX/demo"
python -m papertrail reconcile validate \
  --report "$D/integrity-review-snapshot.json" \
  --manuscript "$EX/manuscript.md" --ledger "$EX/ledger.json" \
  --binding "$D/integrity-binding-v11.json" \
  --decisions "$D/稿證_v11_證據與人工覆核清冊.xlsx" --out "$RUN/check-demo"
```

## 投稿匿名風險初篩

每次 `review` 會標記可抽取正文中的 email、部分電話格式及明確作者欄位用語。DOCX另檢查作者／最後修改者中繼資料、批註檔存在及常見追蹤修訂XML標記。風險提示不重印匹配的個人資料，只列類別及位置；不會刪除任何資料或產生「匿名版」。

**零提示不代表匿名通過。** 引用、機構自述、致謝、檔名、圖片、頁首頁尾、註腳、資助資訊與間接身分線索仍需人工核對。電話規則可能誤報；公開聯絡資料及引用中的作者標籤也可能不屬於投稿身分洩漏，須依刊方匿名要求判斷。批註／修訂標記存在只代表需檢查，不代表內容一定洩漏身分。損壞或超過掃描限制的XML會記錄「未完成」，不冒充無風險。

審查報告不是匿名投稿附件：主張表、protocol、來源ID或定位若含個資，仍可能出現在報告或CSV。請先人工去識別，再決定是否分享。

## 文獻研究程序

`review-protocol.json` 是物件，以下欄位的值均為非空文字；不適用請附理由，不能只填 `true`。資料缺漏列為「待補資料」，有陳述仍是「人工覆核」，不把勾選當成完成。

| 欄位 | 應留下的依據 |
| --- | --- |
| contribution | 研究問題、概念界定、理論或經驗貢獻及相較既有研究的增量 |
| search_strategy | 資料庫、完整檢索式、檢索日、時間、語言與取得範圍 |
| selection | 納排理由、篩選方式與紀錄；目的性取樣不冒稱完整母體 |
| source_criticism | 來源立場、獨立性、品質、可取得程度與官方敘事偏差 |
| synthesis | 理論、方法、發現與證據比較，不能只逐篇摘要 |
| counterevidence | 反例、競爭解釋及相反結果的處理 |
| scope | 時空與案例範圍、分析層級、因果與外推限制 |
| ethics | 倫理、利益衝突、個資、版權、AI使用揭露與資料可得性 |
| journal_fit | 目標期刊當期規範及查核日期、匿名與投稿聲明 |

這是社會科學投稿前的透明性清單，不是所有國際期刊的統一規範。敘事、範疇、系統性回顧、文件分析與個案研究須依設計分別說明；需要採用特定報告準則時，由作者查閱原規範並說明適用範圍。

## 主張與證據分開

`claims.json` 例子（來源ID必須存在於自己的材料表；文字與位置由作者提供）：

```json
[
  {
    "id": "C1",
    "statement": "這裡填原稿中需要審查的一句話。",
    "manuscript_locator": "第二節第三段",
    "sources": [
      {"id": "R-example", "locator": "第12頁第二段", "relation": "supports"}
    ]
  }
]
```

`relation` 為 `supports`、`contradicts`、`context` 或 `uncertain`，全部是作者登記，不是工具認證。文獻卡有DOI、題名或摘要，不代表讀過全文；原文定位與支持強度需逐條覆核。研究問題 `Q` 只能構成研究背景，不能作為事實主張證據。反對、背景與不確定來源不自動計為支持。沒有列入表中的主張也不算已核。

`references.json` 可新增 `reading_status`：`unverified`（預設）、`metadata_only`、`excerpt_read`、`full_text_read`。既有文獻卡保持相容，未填者不推定已讀全文。即使填 `full_text_read` 也只是作者登記，不等於工具已下載原文或驗證支持關係。

審查分四輪由人完成：問題與論證結構、來源及外推界線、學術語言與臺灣用語、投稿文件一致性。語言調整應保護術語、原始題名、引文、數字與保留語，不將學術文章自動口語化。工具目前只標記部分因果詞，**不宣稱完整語言審校或語意判讀**。

作者可另存修訂決策表：`finding_id、接受/部分接受/不接受/待查、理由、補充證據、修訂版位置`。確認後自行改稿並再次審查；本命令不提供自動改寫或接受全部意見的捷徑。

## 已知限制與隱私

- Markdown與文字檔以抽取行號定位；DOCX只抽取正文段落與表格，不保持頁碼或原順序，亦未完整抽取註腳、追蹤修訂、文字方塊及圖片，須另核原稿。
- 精確字串找不到可能來自換行或抽取差異，不自動判為不存在的主張。
- 工具不下載全文、不查撤稿、不評估研究品質分數，不判定相關性、因果性或研究發現真假。
- 報告可能包含稿件主張、檔案定位與方法資訊。只在受信任的本機使用；不得直接把私人稿件、訪談、收款資訊、API金鑰或產出報告提交公開repo。這不是自動匿名化工具。
- `build --model` 仍會向選用Ollama傳送材料。非loopback端點需要另加 `--allow-remote` 明示許可；許可不代表端點安全，傳送前自行去識別與查核資料權限。

## 概念參考與授權界線

本次新增程式與文字為獨立實作，未搬入下列倉庫的程式或提示詞，未執行其安裝腳本。授權紀錄以2026-11-18檢視為準；後續若引入原始內容必須重新檢查授權與署名義務。

| 專案 | 查得授權 | 僅參考的概念 |
| --- | --- | --- |
| [WenyuChiou/academic-writing-skills](https://github.com/WenyuChiou/academic-writing-skills) | MIT | 分階段審查與作者決策 |
| [binary-husky/gpt_academic](https://github.com/binary-husky/gpt_academic) | GPL-3.0 | 長文件處理與原文對照；不嵌入其程式 |
| [Imbad0202/academic-research-skills](https://github.com/Imbad0202/academic-research-skills) | CC BY-NC 4.0 | 來源定位、競爭解釋與修訂追蹤；不納入提示詞 |
| [Raymondhou0917/speak-human-tw](https://github.com/Raymondhou0917/speak-human-tw) | MIT | 臺灣用語檢視與事實保護；不採自動改寫 |

MIT是本專案獨立程式的授權，不代表以上所有參考倉庫都採MIT，也不代表國際審查認證。
